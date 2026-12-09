import { View, div, image, svg } from "gpui-kit";
import { Button, HoverCard, h_flex, v_flex } from "gpui-base";
import { appHome, checking, exec, layout, notify, panes, props, readTextFile, run, setShared, settings, shared, spaces, theme, updates, window } from "herdr";

const providers = [
  { id: "codex", name: "Codex", icon: "codex" },
  { id: "agy", name: "Antigravity", icon: "antigravity" },
  { id: "claude", name: "Claude Code", icon: "claude" },
];
const periods = [
  ["300", "5 小时窗口", "5h"],
  ["10080", "周限额", "周"],
];
const CACHE_MAX_AGE_SECONDS = 30 * 60;
const CLOCK_SKEW_TOLERANCE_SECONDS = 60;
const NARROW_PANE_WIDTH = 560;
const cacheKey = id => "cli-quota.snapshot." + id;
const hasSnapshot = data => Number.isFinite(data?.checkedAt) && Array.isArray(data.groups)
  && data.groups.length > 0 && data.groups.every(group => group?.windows);
const isWindows = () => window()?.platform === "windows" || /^[A-Z]:[\\/]|^\\\\/i.test(appHome());
const clock = date => date.toTimeString().slice(0, 5);
const entryMode = () => props()?.mode === "entry" || props()?.mode === "dock";
const dockMode = () => props()?.mode === "dock";
const stop = (_e, cx) => cx.stop_propagation();

function kubaiUi(name, size = 15) {
  const dark = settings()?.dark !== false;
  return image(`mods/cli-projects/icons/${dark ? "ui-dark" : "ui-light"}/${name}.svg`).w(size).h(size).flex_none();
}

async function showInsights() {
  const active = spaces().find(space => space.active);
  const tabIds = new Set(active?.tabs.map(tab => tab.id) ?? []);
  const open = panes().find(pane => pane.mod === "insights" && tabIds.has(pane.tab));
  if (open) {
    const zoomed = panes().find(pane => pane.tab === open.tab && pane.zoomed);
    if (zoomed && zoomed.pane !== open.pane) run("pane.zoom", { pane: zoomed.pane });
    return run("pane.focus", { pane: open.pane });
  }
  const entry = await readTextFile(appHome() + "/mods/insights/main.js").catch(() => null);
  if (!entry) {
    notify({ title: "请先安装 Herdr Insights Mod", level: "info" });
    return;
  }
  return run("tab.new", { name: "Insights", mod: "insights" });
}

function sidebarWidth(node) {
  if (node?.id === "sidebar") return node.size?.px;
  for (const child of node?.children ?? []) {
    const found = sidebarWidth(child);
    if (Number.isFinite(found)) return found;
  }
  return undefined;
}

function isQuotaActive() {
  const active = spaces().find(space => space.active);
  const activeTab = active?.tabs.find(tab => tab.active);
  if (!activeTab) return false;
  return panes().some(pane => pane.mod === "cli-quota" && pane.tab === activeTab.id);
}

function showQuota() {
  const active = spaces().find(space => space.active);
  const tabIds = new Set(active?.tabs.map(tab => tab.id) ?? []);
  const open = panes().find(pane => pane.mod === "cli-quota" && tabIds.has(pane.tab));
  if (!open) return run("tab.new", { name: "Agent 额度", mod: "cli-quota" });
  const zoomed = panes().find(pane => pane.tab === open.tab && pane.zoomed);
  if (zoomed && zoomed.pane !== open.pane) run("pane.zoom", { pane: zoomed.pane });
  return run("pane.focus", { pane: open.pane });
}

function quotaScriptPath() {
  const home = String(appHome()).replace(/^\\\\\?\\/, "").replace(/\\/g, "/")
    .replace(/^([A-Z]):\//i, (_, drive) => "/mnt/" + drive.toLowerCase() + "/");
  return home + "/mods/cli-quota/quota.py";
}

function runQuotaScript(arg, timeout = 18000) {
  const args = ["-lc", 'exec python3 "$@"', "sh", quotaScriptPath(), arg];
  return exec("sh", args, isWindows() ? { on: "wsl", timeout } : { timeout });
}

function formatPercent(value) {
  const clamped = Math.max(0, Math.min(100, value));
  const rounded = Math.round(clamped * 10) / 10;
  return Number.isInteger(rounded) ? `${rounded}%` : `${rounded.toFixed(1)}%`;
}

function quotaTone(remaining, expired, t) {
  if (expired) return t.muted;
  if (remaining <= 10) return t.blocked;
  if (remaining <= 30) return t.working;
  return t.done ?? t.accent;
}

function formatResetParts(reset, remaining, now) {
  if (!reset) {
    if (remaining >= 99.9) {
      return { left: "满额待使用", right: "开始消耗后计时", compact: "满额待用", at: "", detail: "当前满额未使用，开始消耗后计算恢复时间" };
    }
    return { left: "未提供恢复时间", right: "", compact: "无恢复时间", at: "", detail: "来源暂未返回恢复时间" };
  }
  const date = new Date(reset * 1000);
  const mins = Math.ceil((date.getTime() - now) / 60000);
  if (mins <= 0) {
    return { left: "已到恢复时间", right: "等待刷新", compact: "已到点", at: "", detail: "已到达预计恢复时间，点击刷新获取最新额度" };
  }
  const days = Math.floor(mins / 1440);
  const hours = Math.floor((mins % 1440) / 60);
  const remMins = mins % 60;
  const countdown = days
    ? `${days} 天 ${hours} 小时`
    : hours
      ? (remMins ? `${hours} 小时 ${remMins} 分` : `${hours} 小时`)
      : `${mins} 分钟`;

  const nowDate = new Date(now);
  const todayStart = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate()).getTime();
  const targetStart = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const dayDiff = Math.round((targetStart - todayStart) / 86400000);
  const dayPrefix = dayDiff === 0 ? "今天" : dayDiff === 1 ? "明天" : `${date.getMonth() + 1}/${date.getDate()}`;
  const atText = `${dayPrefix} ${clock(date)}`;

  return {
    left: `剩 ${countdown}`,
    right: `${atText} 恢复`,
    compact: days ? `${days}天${hours}时` : hours ? (remMins ? `${hours}h${remMins}m` : `${hours}h`) : `${mins}分`,
    at: atText,
    detail: `预计 ${atText} 恢复（剩余 ${countdown}）`,
  };
}

function formatCheckedAt(checkedAt, now) {
  const checked = new Date(checkedAt * 1000);
  const sameDay = checked.toDateString() === new Date(now).toDateString();
  return (sameDay ? "" : `${checked.getMonth() + 1}/${checked.getDate()} `) + clock(checked);
}

function readCachedSnapshot(id, liveData, now) {
  if (liveData) return liveData;
  const snapshot = shared(cacheKey(id));
  if (!hasSnapshot(snapshot)) return null;
  const age = now / 1000 - (snapshot.cachedAt ?? snapshot.checkedAt);
  if (age < -CLOCK_SKEW_TOLERANCE_SECONDS || age > CACHE_MAX_AGE_SECONDS) return null;
  return snapshot;
}

function summarizeQuotas(getData, now) {
  let connected = 0;
  let lowest = null;
  let nearestReset = null;
  const tooltipLines = ["Agent 额度"];

  for (const provider of providers) {
    const data = getData(provider.id);
    if (!data) continue;
    connected += 1;
    const parts = [];

    for (const group of data.groups) {
      const winParts = [];
      for (const [key, label, shortLabel] of periods) {
        const win = group.windows?.[key];
        if (!Number.isFinite(win?.used)) continue;
        const remaining = Math.max(0, Math.min(100, Number((100 - win.used).toFixed(2))));
        const expired = Boolean(win.reset && win.reset * 1000 <= now);
        winParts.push(`${shortLabel} ${formatPercent(remaining)}`);

        if (!expired && (!lowest || remaining < lowest.remaining)) {
          const scope = group.name ? `${provider.name} · ${group.name} · ${label}` : `${provider.name} · ${label}`;
          lowest = { remaining, scope, provider: provider.name, label };
        }
        if (win.reset && win.reset * 1000 > now && (!nearestReset || win.reset < nearestReset.reset)) {
          const scope = group.name ? `${provider.name} · ${group.name} · ${shortLabel}` : `${provider.name} · ${shortLabel}`;
          nearestReset = { reset: win.reset, scope };
        }
      }
      if (winParts.length) {
        parts.push(group.name ? `${group.name}: ${winParts.join(" / ")}` : winParts.join(" · "));
      }
    }
    if (parts.length) tooltipLines.push(`${provider.name} · ${parts.join(" | ")}`);
  }

  return { connected, lowest, nearestReset, tooltip: tooltipLines.join("\n") };
}

function providerBadge(data, error, pending, t, now) {
  if (pending && !data) return { text: "读取中", color: t.muted, dot: t.working };
  if (!data && error) return { text: "未就绪", color: t.muted, dot: t.dim };
  if (!data) return null;
  let minRem = 100;
  let hasActive = false;
  for (const group of data.groups) {
    for (const [key] of periods) {
      const win = group.windows?.[key];
      if (!Number.isFinite(win?.used)) continue;
      if (win.reset && win.reset * 1000 <= now) continue;
      hasActive = true;
      minRem = Math.min(minRem, Math.max(0, 100 - win.used));
    }
  }
  if (!hasActive) return { text: "待刷新", color: t.muted, dot: t.dim };
  if (minRem <= 10) return { text: "即将耗尽", color: t.blocked, dot: t.blocked };
  if (minRem <= 30) return { text: "余量偏低", color: t.working, dot: t.working };
  return { text: "余量充足", color: t.done ?? t.accent, dot: t.done ?? t.accent };
}

function quotaTile(id, label, data, t, now) {
  const base = v_flex().id(id).flex_1().min_w(0).p(11).gap(7).rounded(8)
    .border_1().border_color(t.border).bg(t.background);

  if (!Number.isFinite(data?.used)) {
    return base
      .child(h_flex().justify_between().items_center().gap(6)
        .child(div().text_size(12).font_medium().text_color(t.muted).child(label))
        .child(div().text_size(13).font_medium().text_color(t.dim).child("—")))
      .child(div().w_full().h(6).rounded(3).bg(t.raised))
      .child(div().text_size(11).text_color(t.dim).child("当前账号未返回该窗口"));
  }

  const used = Math.max(0, Math.min(100, Number(data.used)));
  const remaining = Math.max(0, Math.min(100, Number((100 - used).toFixed(2))));
  const expired = Boolean(data.reset && data.reset * 1000 <= now);
  const color = quotaTone(remaining, expired, t);
  const pctText = formatPercent(remaining);
  const reset = formatResetParts(data.reset, remaining, now);
  const fillRatio = remaining <= 0 ? 0 : Math.max(0.02, Math.min(1, remaining / 100));

  const bar = h_flex().w_full().h(6).rounded(3).bg(t.raised).overflow_hidden();
  if (fillRatio > 0) bar.child(div().h_full().flex_1().flex_grow(fillRatio).rounded(3).bg(color));
  if (fillRatio < 1) bar.child(div().flex_1().flex_grow(1 - fillRatio));

  const tip = `${label} · 剩余 ${remaining}%（已用 ${Number(used.toFixed(2))}%）\n${reset.detail}`;

  return base.tooltip(tip)
    .child(h_flex().justify_between().items_baseline().gap(8)
      .child(h_flex().min_w(0).items_center().gap(6)
        .child(div().truncate().text_size(12).font_medium().text_color(t.muted).child(label))
        .when(expired, el => el.child(div().px(5).py(1).rounded(4).bg(t.raised).text_size(10).text_color(t.dim).child("待更新"))))
      .child(h_flex().flex_none().items_baseline().gap(3)
        .when(expired, el => el.child(div().text_size(10.5).text_color(t.dim).child("上次")))
        .child(div().text_size(17).font_semibold().text_color(color).child(pctText))))
    .child(bar)
    .child(h_flex().justify_between().items_center().gap(8).text_size(11)
      .child(div().min_w(0).truncate().text_color(expired ? t.dim : t.muted).child(reset.left))
      .when(Boolean(reset.right), el => el.child(div().flex_none().whitespace_nowrap().text_color(t.dim).child(reset.right))));
}

function skeletonTile(id, label, t) {
  return v_flex().id(id).flex_1().min_w(0).p(11).gap(7).rounded(8)
    .border_1().border_color(t.border).bg(t.background)
    .child(h_flex().justify_between().items_center().gap(6)
      .child(div().text_size(12).font_medium().text_color(t.muted).child(label))
      .child(div().text_size(12).text_color(t.dim).child("…")))
    .child(div().w_full().h(6).rounded(3).bg(t.raised))
    .child(div().text_size(11).text_color(t.dim).child("正在查询本地 CLI 额度…"));
}

export default class AgentQuota extends View {
  init(_p, cx) {
    this.data = {};
    this.errors = {};
    this.loading = new Set();
    this.configuringClaude = false;
    this.viewWidth = 960;
    this.entryWidth = null;
    if (checking()) return;
    if (entryMode()) {
      cx.timer.every(60000, tickCx => tickCx.notify());
      return;
    }
    this.refreshAll(cx);
    cx.timer.every(60000, tickCx => tickCx.notify());
  }

  refreshProvider(id, cx) {
    if (this.loading.has(id)) return;
    this.loading.add(id);
    delete this.errors[id];
    cx.notify();
    cx.spawn(async taskCx => {
      try {
        const result = await runQuotaScript(id);
        if (result.code !== 0) throw new Error();
        const data = JSON.parse(result.stdout);
        if (data.error) this.errors[id] = data.error;
        else if (hasSnapshot(data)) {
          this.data[id] = data;
          setShared(cacheKey(id), { ...data, cachedAt: Date.now() / 1000 });
        } else throw new Error();
      } catch {
        this.errors[id] = "无法运行额度读取程序";
      } finally {
        this.loading.delete(id);
        taskCx.notify();
      }
    });
  }

  refreshAll(cx) {
    for (const { id } of providers) {
      this.refreshProvider(id, cx);
    }
  }

  configureClaude(cx) {
    if (this.configuringClaude) return;
    this.configuringClaude = true;
    cx.notify();
    cx.spawn(async taskCx => {
      try {
        const result = await runQuotaScript("configure-claude", 12000);
        const msg = (result.stdout || result.stderr || "").trim();
        if (result.code === 0) {
          notify({
            title: "Claude Code 额度采样已启用",
            body: msg || "在 Claude Code 中发送一条消息后即可自动采集 5 小时与周限额",
            level: "success",
          });
          this.refreshProvider("claude", taskCx);
        } else {
          notify({
            title: "无法自动配置 Claude 采样",
            body: msg || "请手动检查 ~/.claude/settings.json 的 statusLine 配置",
            level: "warning",
          });
        }
      } catch {
        notify({ title: "启用 Claude 采样失败", body: "无法执行配置脚本", level: "error" });
      } finally {
        this.configuringClaude = false;
        taskCx.notify();
      }
    });
  }

  renderHoverMeter(id, shortLabel, data, t, now) {
    if (!Number.isFinite(data?.used)) {
      return v_flex().id(id).flex_1().min_w(0).p(7).gap(4).rounded(6)
        .border_1().border_color(t.border).bg(t.background)
        .child(h_flex().justify_between().items_center().gap(4)
          .child(div().text_size(10.5).text_color(t.muted).child(shortLabel))
          .child(div().text_size(11).text_color(t.dim).child("—")))
        .child(div().w_full().h(4).rounded(2).bg(t.raised))
        .child(div().text_size(10).text_color(t.dim).truncate().child("未返回"));
    }

    const used = Math.max(0, Math.min(100, Number(data.used)));
    const remaining = Math.max(0, Math.min(100, Number((100 - used).toFixed(2))));
    const expired = Boolean(data.reset && data.reset * 1000 <= now);
    const color = quotaTone(remaining, expired, t);
    const reset = formatResetParts(data.reset, remaining, now);
    const fillRatio = remaining <= 0 ? 0 : Math.max(0.03, Math.min(1, remaining / 100));

    const bar = h_flex().w_full().h(4).rounded(2).bg(t.raised).overflow_hidden();
    if (fillRatio > 0) bar.child(div().h_full().flex_1().flex_grow(fillRatio).rounded(2).bg(color));
    if (fillRatio < 1) bar.child(div().flex_1().flex_grow(1 - fillRatio));

    const resetLine = reset.at ? `剩 ${reset.compact} · ${reset.at}` : reset.compact;

    return v_flex().id(id).flex_1().min_w(0).p(7).gap(5).rounded(6)
      .border_1().border_color(t.border).bg(t.background)
      .child(h_flex().justify_between().items_baseline().gap(4)
        .child(div().text_size(10.5).font_medium().text_color(t.muted).child(shortLabel))
        .child(div().text_size(13.5).font_semibold().text_color(color).child(formatPercent(remaining))))
      .child(bar)
      .child(div().text_size(10).text_color(t.dim).truncate().child(resetLine));
  }

  renderHoverCard(summary, t, now) {
    const anyLoading = this.loading.size > 0;
    const nearest = summary.nearestReset;
    const nearestParts = nearest ? formatResetParts(nearest.reset, 50, now) : null;

    return v_flex().id("quota-hover-card").w(324).p(12).gap(9).rounded(10)
      .bg(t.popover).border_1().border_color(t.border).shadow_lg()
      .on_mouse_down("left", stop)
      .child(h_flex().w_full().justify_between().items_center().gap(8)
        .child(h_flex().min_w(0).items_center().gap(6)
          .child(kubaiUi("gauge", 14))
          .child(div().truncate().text_size(12.5).font_semibold().text_color(t.foreground).child("Agent 额度速览")))
        .child(h_flex().flex_none().items_center().gap(5)
          .child(Button.new("quota-hover-refresh").h(22).px(7).rounded(5).text_size(11)
            .border_1().border_color(t.border).bg(t.surface).text_color(t.muted)
            .hover(s => s.bg(t.hover).text_color(t.foreground))
            .cursor_pointer().disabled(anyLoading)
            .on_mouse_down("left", stop)
            .on_click((_e, cx) => this.refreshAll(cx))
            .child(h_flex().items_center().gap(4)
              .when(anyLoading, el => el.child(svg("mods/workspace-chrome/spinner.svg").size(10).flex_none().text_color(t.working).spin(900)))
              .child(anyLoading ? "刷新中" : "刷新")))
          .child(Button.new("quota-hover-detail").h(22).px(7).rounded(5).text_size(11)
            .border_1().border_color(t.border).bg(t.raised).text_color(t.foreground)
            .hover(s => s.bg(t.hover)).cursor_pointer()
            .on_mouse_down("left", stop)
            .on_click(() => showQuota())
            .child("详情"))))
      .child(div().h(1).w_full().bg(t.border))
      .child(v_flex().w_full().gap(7)
        .children(providers.map(provider => {
          const { id, name, icon } = provider;
          const data = readCachedSnapshot(id, this.data[id], now);
          const error = this.errors[id];
          const pending = this.loading.has(id);

          if (!data) {
            return h_flex().id("hover-empty-" + id).w_full().px(9).py(6).gap(8).rounded(7)
              .border_1().border_color(t.border).bg(t.surface).justify_between().items_center()
              .child(h_flex().min_w(0).items_center().gap(6)
                .child(image("icons/" + icon + ".svg").size(14).flex_none())
                .child(div().truncate().text_size(11.5).font_medium().text_color(t.muted).child(name)))
              .child(h_flex().flex_none().items_center().gap(5).text_size(10.5).text_color(t.dim)
                .when(pending, el => el.child(svg("mods/workspace-chrome/spinner.svg").size(10).flex_none().text_color(t.working).spin(900)))
                .child(div().truncate().max_w(160).child(pending ? "查询中…" : error || "暂无缓存")));
          }

          const badge = providerBadge(data, error, pending, t, now);
          const checkedText = formatCheckedAt(data.checkedAt, now);

          return v_flex().id("hover-card-" + id).w_full().p(9).gap(7).rounded(8)
            .border_1().border_color(t.border).bg(t.surface)
            .child(h_flex().w_full().justify_between().items_center().gap(6)
              .child(h_flex().min_w(0).items_center().gap(6)
                .child(image("icons/" + icon + ".svg").size(15).flex_none())
                .child(div().truncate().text_size(12).font_semibold().text_color(t.foreground).child(name))
                .when(Boolean(badge), el => el.child(div().size(5).rounded_full().flex_none().bg(badge.dot))))
              .child(div().flex_none().text_size(10.5).text_color(t.dim).child(pending ? "刷新中…" : checkedText)))
            .children(data.groups.map((group, gi) => v_flex().w_full().gap(5)
              .when(Boolean(group.name), el => el.child(h_flex().items_center().gap(5)
                .child(div().w(2.5).h(9).rounded(2).bg(t.accent))
                .child(div().text_size(10.5).font_medium().text_color(t.muted).truncate().child(group.name))))
              .child(h_flex().w_full().gap(7)
                .children(periods.map(([key, _label, shortLabel]) =>
                  this.renderHoverMeter(`hm-${id}-${gi}-${key}`, shortLabel === "5h" ? "5 小时" : "周限额", group.windows[key], t, now))))));
        })))
      .child(h_flex().w_full().justify_between().items_center().gap(8).text_size(10.5).text_color(t.dim)
        .child(div().min_w(0).truncate().child(
          nearestParts ? `最近恢复：${nearest.scope}（剩 ${nearestParts.compact}）` : "点击左侧入口或「详情」查看完整视图"))
        .child(div().flex_none().child(`${summary.connected}/${providers.length} 已就绪`)));
  }

  renderEntry(t) {
    const rawSidebar = sidebarWidth(layout());
    const effectiveWidth = Number.isFinite(rawSidebar) && rawSidebar > 0
      ? rawSidebar
      : (Number.isFinite(this.entryWidth) && this.entryWidth > 0 ? this.entryWidth : 280);
    const compact = effectiveWidth < 160;
    const active = isQuotaActive();
    const now = Date.now();
    const summary = summarizeQuotas(id => readCachedSnapshot(id, this.data[id], now), now);
    const lowest = summary.lowest;
    const lowestTone = lowest ? quotaTone(lowest.remaining, false, t) : t.dim;
    const lowAlert = Boolean(lowest && lowest.remaining <= 30);
    const expandedBtnWidth = Math.max(120, Math.floor(effectiveWidth) - 16);

    const trigger = Button.new("quota-open").h(28).rounded(6).cursor_pointer()
      .when(compact, el => el.w(28).px(0).justify_center().relative())
      .when(!compact, el => el.w(expandedBtnWidth).px(8).justify_between())
      .border_1().border_color("#00000000")
      .bg(active ? t.selected : t.chrome)
      .text_color(active ? t.foreground : t.muted)
      .hover(s => s.bg(active ? t.selected : t.hover).text_color(t.foreground))
      .focus(s => s.border_color(t.accent).text_color(t.foreground))
      .accessibility_label("打开 Agent 额度")
      .on_mouse_down("left", stop)
      .on_click(() => showQuota())
      .child(h_flex().min_w(0).items_center().gap(6).text_size(12)
        .child(kubaiUi("gauge", 15))
        .when(!compact, el => el.child(div().truncate().child("Agent 额度"))))
      .when(compact && lowAlert, el => el.child(div().size(5).rounded_full().bg(lowestTone).absolute().top(5).right(5)))
      .when(!compact && Boolean(lowest), el => el.child(h_flex().flex_none().items_center().gap(4)
        .px(5).py(1).rounded(4)
        .when(lowAlert, badge => badge.bg(t.raised))
        .child(div().size(5).rounded_full().flex_none().bg(lowestTone))
        .child(div().text_size(10.8).font_medium().text_color(lowAlert ? lowestTone : t.dim)
          .child(formatPercent(lowest.remaining)))));

    return h_flex().id("quota-entry-bar").size_full().items_center().bg(t.chrome)
      .when(compact, el => el.justify_center())
      .when(!compact, el => el.px(8))
      .on_size_change((size, sizeCx) => {
        const zoom = Number(settings()?.zoom) > 0 ? Number(settings().zoom) : 1;
        const nextWidth = size.width / zoom;
        if (!Number.isFinite(this.entryWidth) || Math.abs(nextWidth - this.entryWidth) >= 2) {
          this.entryWidth = nextWidth;
          sizeCx.notify();
        }
      })
      .child(HoverCard.new("quota-entry-hover")
        .anchor("bottom_left")
        .open_delay(180)
        .close_delay(280)
        .trigger(trigger)
        .content(this.renderHoverCard(summary, t, now)));
  }

  renderOverview(summary, t, now) {
    const lowest = summary.lowest;
    const lowestColor = lowest ? quotaTone(lowest.remaining, false, t) : t.dim;
    const nearest = summary.nearestReset;
    const nearestParts = nearest ? formatResetParts(nearest.reset, 50, now) : null;
    const narrow = this.viewWidth < NARROW_PANE_WIDTH;

    const cell = (id, label, value, note, color) => v_flex().id(id).flex_1().min_w(0).gap(2).px(12).py(9)
      .child(div().text_size(10.5).text_color(t.dim).truncate().child(label))
      .child(div().text_size(15).font_semibold().text_color(color ?? t.foreground).truncate().child(value))
      .when(Boolean(note), el => el.child(div().text_size(11).text_color(t.muted).truncate().tooltip(note).child(note)));

    const container = narrow
      ? v_flex().w_full().rounded(10).border_1().border_color(t.border).bg(t.surface)
      : h_flex().w_full().rounded(10).border_1().border_color(t.border).bg(t.surface).items_stretch();

    return container
      .child(cell("overview-connected", "已读取账号", `${summary.connected} / ${providers.length}`,
        summary.connected === providers.length ? "三家 CLI 均已就绪" : "按各 CLI 本地登录态独立读取", t.foreground))
      .child(narrow ? div().h(1).w_full().bg(t.border) : div().w(1).bg(t.border))
      .child(cell("overview-lowest", "当前最低余量",
        lowest ? formatPercent(lowest.remaining) : "—",
        lowest ? lowest.scope : "暂无可用窗口数据", lowestColor))
      .child(narrow ? div().h(1).w_full().bg(t.border) : div().w(1).bg(t.border))
      .child(cell("overview-reset", "最近恢复窗口",
        nearestParts ? nearestParts.left : "—",
        nearest ? `${nearest.scope} · ${nearestParts.right}` : "暂无倒计时窗口", t.foreground));
  }

  renderCard(provider, t, now) {
    const { id, name, icon } = provider;
    const data = readCachedSnapshot(id, this.data[id], now);
    const error = this.errors[id];
    const pending = this.loading.has(id);
    const narrow = this.viewWidth < NARROW_PANE_WIDTH;
    const badge = providerBadge(data, error, pending, t, now);
    const updated = data
      ? (id === "claude" ? "会话采样 " : pending || error ? "上次读取 " : "读取于 ") + formatCheckedAt(data.checkedAt, now)
      : "";
    const showConfigureClaude = id === "claude" && !data && Boolean(error) && error.includes("等待 Claude Code");

    const rowContainer = () => (narrow ? v_flex() : h_flex()).w_full().gap(10);

    return v_flex().id("quota-card-" + id).flex_none().gap(11).w_full().p(14).rounded(10)
      .border_1().border_color(t.border).bg(t.surface)
      .child(h_flex().justify_between().gap(8).items_center()
        .child(h_flex().min_w(0).gap(8).items_center()
          .child(image("icons/" + icon + ".svg").size(19).flex_none())
          .child(div().min_w(0).truncate().text_size(14.5).font_semibold().text_color(t.foreground).child(name))
          .when(Boolean(badge), el => el.child(h_flex().flex_none().items_center().gap(4)
            .px(6).py(2).rounded(5).bg(t.raised)
            .child(div().size(5).rounded_full().flex_none().bg(badge.dot))
            .child(div().text_size(10.5).font_medium().text_color(badge.color).child(badge.text)))))
        .child(h_flex().flex_none().items_center().gap(8)
          .when(Boolean(pending || updated), el => el.child(h_flex().items_center().gap(5).text_size(11).text_color(t.dim)
            .when(pending, row => row.child(svg("mods/workspace-chrome/spinner.svg").size(11).flex_none().text_color(t.working).spin(900)))
            .child(pending ? (updated ? `${updated} · 刷新中` : "查询中…") : updated)))
          .child(Button.new("quota-refresh-" + id).h(24).px(8).flex_none().rounded(5).text_size(11.5)
            .border_1().border_color(t.border).bg(t.background).text_color(t.muted)
            .hover(s => s.bg(t.hover).text_color(t.foreground))
            .focus(s => s.border_color(t.accent).text_color(t.foreground))
            .cursor_pointer().accessibility_label(`刷新 ${name} 额度`).disabled(pending)
            .on_mouse_down("left", stop)
            .on_click((_e, cx) => this.refreshProvider(id, cx))
            .child(pending ? "刷新中" : "刷新"))))
      .when(Boolean(error), el => el.child(h_flex().w_full().justify_between().items_center().gap(10)
        .px(10).py(8).rounded(7).border_1().border_color(data ? t.blocked : t.border).bg(t.background)
        .child(div().min_w(0).flex_1().text_size(12).text_color(data ? t.blocked : t.muted)
          .child(error + (data ? " · 下方为上次缓存" : "")))
        .when(showConfigureClaude, box => box.child(Button.new("quota-configure-claude")
          .h(24).px(9).flex_none().rounded(5).text_size(11.5)
          .bg(t.raised).border_1().border_color(t.border).text_color(t.foreground)
          .hover(s => s.bg(t.hover)).cursor_pointer().disabled(this.configuringClaude)
          .on_mouse_down("left", stop)
          .on_click((_e, cx) => this.configureClaude(cx))
          .child(this.configuringClaude ? "配置中…" : "启用采样")))))
      .when(pending && !data && !error, el => el.child(rowContainer()
        .child(skeletonTile(`skel-${id}-300`, "5 小时窗口", t))
        .child(skeletonTile(`skel-${id}-10080`, "周限额", t))))
      .children((data?.groups ?? []).map((group, gi) => v_flex().min_w(0).gap(7)
        .when(gi > 0, el => el.pt(8).border_t(1).border_color(t.border))
        .when(Boolean(group.name), el => el.child(h_flex().items_center().gap(6)
          .child(div().w(3).h(11).rounded(2).bg(t.accent))
          .child(div().text_size(12).font_semibold().text_color(t.muted).child(group.name))))
        .child(rowContainer()
          .children(periods.map(([key, label]) => quotaTile(`tile-${id}-${gi}-${key}`, label, group.windows[key], t, now))))));
  }

  renderDock(t) {
    const rawSidebar = sidebarWidth(layout());
    const effectiveWidth = Number.isFinite(rawSidebar) && rawSidebar > 0
      ? rawSidebar
      : (Number.isFinite(this.entryWidth) && this.entryWidth > 0 ? this.entryWidth : 272);
    const compact = effectiveWidth < 160;
    const active = isQuotaActive();
    const now = Date.now();
    const summary = summarizeQuotas(id => readCachedSnapshot(id, this.data[id], now), now);
    const lowest = summary.lowest;
    const lowestTone = lowest ? quotaTone(lowest.remaining, false, t) : t.dim;
    const lowAlert = Boolean(lowest && lowest.remaining <= 30);
    const fillRatio = lowest ? Math.max(0.05, Math.min(1, lowest.remaining / 100)) : 0;
    const hasUpdate = Boolean(updates()?.app?.ready);

    const quotaTrigger = compact
      ? Button.new("quota-dock-open").size(30).px(0).rounded(7).justify_center().relative().cursor_pointer()
          .border_1().border_color(active ? t.accent : "#00000000")
          .bg(active ? t.selected : t.chrome)
          .hover(s => s.bg(active ? t.selected : t.hover))
          .accessibility_label("打开 Agent 额度")
          .on_mouse_down("left", stop)
          .on_click(() => showQuota())
          .child(kubaiUi("gauge", 16))
          .when(lowAlert, el => el.child(div().size(5).rounded_full().bg(lowestTone).absolute().top(5).right(5)))
      : Button.new("quota-dock-open").h(28).px(8).rounded(7).cursor_pointer()
          .border_1().border_color(active ? t.accent : t.border)
          .bg(active ? t.selected : t.surface)
          .text_color(active ? t.foreground : t.muted)
          .hover(s => s.bg(active ? t.selected : t.hover).text_color(t.foreground))
          .accessibility_label("打开 Agent 额度")
          .on_mouse_down("left", stop)
          .on_click(() => showQuota())
          .child(h_flex().items_center().gap(6).text_size(11.5)
            .child(kubaiUi("gauge", 14))
            .child(div().text_color(active ? t.foreground : t.muted).child("额度"))
            .when(Boolean(lowest), el => el
              .child(h_flex().w(26).h(4).rounded(2).bg(t.raised).overflow_hidden().flex_none()
                .child(div().h_full().flex_1().flex_grow(fillRatio).rounded(2).bg(lowestTone))
                .when(fillRatio < 1, bar => bar.child(div().flex_1().flex_grow(1 - fillRatio))))
              .child(div().font_semibold().text_size(11).text_color(lowestTone).child(formatPercent(lowest.remaining)))));

    const dockIcon = (id, iconName, tip, action, dot = false) =>
      Button.new(id).size(28).px(0).flex_none().justify_center().rounded(7).relative().cursor_pointer()
        .border_1().border_color("#00000000")
        .bg(t.chrome)
        .hover(s => s.bg(t.hover))
        .focus(s => s.border_color(t.accent))
        .accessibility_label(tip).tooltip(tip)
        .on_mouse_down("left", stop)
        .on_click(action)
        .child(kubaiUi(iconName, 15))
        .when(dot, el => el.child(div().size(5).rounded_full().bg(t.accent).absolute().top(5).right(5)));

    return h_flex().id("quota-dock-bar").size_full().items_center().bg(t.chrome).border_t(1).border_color(t.border)
      .when(compact, el => el.justify_center())
      .when(!compact, el => el.px(8).justify_between().gap(4))
      .on_size_change((size, sizeCx) => {
        const zoom = Number(settings()?.zoom) > 0 ? Number(settings().zoom) : 1;
        const nextWidth = size.width / zoom;
        if (!Number.isFinite(this.entryWidth) || Math.abs(nextWidth - this.entryWidth) >= 2) {
          this.entryWidth = nextWidth;
          sizeCx.notify();
        }
      })
      .child(HoverCard.new("quota-dock-hover")
        .anchor("bottom_left")
        .open_delay(180)
        .close_delay(280)
        .trigger(quotaTrigger)
        .content(this.renderHoverCard(summary, t, now)))
      .when(!compact, el => el.child(h_flex().flex_none().items_center().gap(2)
        .child(dockIcon("dock-insights", "chart-bar", "Insights 用量统计", () => showInsights()))
        .child(dockIcon("dock-machine", "server", "添加 / 管理远端主机", () => run("mod.open", { name: "machine-add" })))
        .child(dockIcon("dock-settings", "settings", "应用设置", () => run("app.settings"), hasUpdate))));
  }

  render() {
    const t = theme();
    if (dockMode()) return this.renderDock(t);
    if (entryMode()) return this.renderEntry(t);
    const now = Date.now();
    const anyLoading = this.loading.size > 0;
    const summary = summarizeQuotas(id => readCachedSnapshot(id, this.data[id], now), now);

    return v_flex().id("quota-root").size_full().min_h(0).bg(t.background)
      .on_size_change((size, sizeCx) => {
        const zoom = Number(settings()?.zoom) > 0 ? Number(settings().zoom) : 1;
        const nextWidth = size.width / zoom;
        const prevNarrow = this.viewWidth < NARROW_PANE_WIDTH;
        this.viewWidth = nextWidth;
        if ((nextWidth < NARROW_PANE_WIDTH) !== prevNarrow) sizeCx.notify();
      })
      .child(v_flex().flex_none().w_full().items_center().px(20).py(14).border_b(1).border_color(t.border)
        .child(h_flex().w_full().max_w(900).justify_between().items_center().gap(12)
          .child(v_flex().min_w(0).gap(4)
            .child(h_flex().items_center().gap(8)
              .child(div().text_size(18).font_semibold().text_color(t.foreground).child("Agent 额度"))
              .child(div().px(6).py(2).rounded(5).bg(t.raised).text_size(10.5).text_color(t.muted)
                .child(isWindows() ? "WSL 当前账号" : "当前账号")))
            .child(div().text_size(12).text_color(t.muted)
              .child("5 小时与周限额实时监控 · 恢复时间按本地时区显示")))
          .child(Button.new("quota-refresh").h(28).px(12).flex_none().rounded(6).text_size(12)
            .border_1().border_color(t.border).bg(t.surface).text_color(t.foreground)
            .hover(s => s.bg(t.hover)).focus(s => s.border_color(t.accent))
            .cursor_pointer().accessibility_label("全部刷新").disabled(anyLoading)
            .on_mouse_down("left", stop)
            .on_click((_e, cx) => this.refreshAll(cx))
            .child(h_flex().items_center().gap(6)
              .when(anyLoading, el => el.child(svg("mods/workspace-chrome/spinner.svg").size(12).flex_none().text_color(t.working).spin(900)))
              .child(anyLoading ? "刷新中…" : "全部刷新")))))
      .child(v_flex().id("quota-scroll").flex_1().min_h(0).px(20).py(14).items_center().overflow_y_scrollbar()
        .child(v_flex().w_full().max_w(900).flex_none().gap(12)
          .when(summary.connected > 0, el => el.child(this.renderOverview(summary, t, now)))
          .children(providers.map(provider => this.renderCard(provider, t, now)))));
  }
}
