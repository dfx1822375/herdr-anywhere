import { View, div } from "gpui-kit";
import { Button, h_flex, v_flex } from "gpui-base";
import { appHome, checking, closeOverlay, exec, hc, props, theme, window } from "herdr";

const tokens = ["非缓存输入", "输出", "缓存读取", "缓存写入"];
const providerNames = { codex: "Codex", claude: "Claude Code", antigravity: "Antigravity" };
const integer = n => String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
const compact = n => n >= 1e8 ? (n / 1e8).toFixed(2) + " 亿" : n >= 1e4 ? (n / 1e4).toFixed(1) + " 万" : integer(n);
const now = () => new Date().toTimeString().slice(0, 8);
const shortName = path => (path ?? "").replace(/[\\/]+$/, "").split(/[\\/]/).filter(Boolean).slice(-2).join("/") || path || "";
const shortSession = id => !id ? "" : id.length <= 16 ? id : `${id.slice(0, 8)}…${id.slice(-4)}`;

function toWslPath(raw) {
  return String(raw ?? "")
    .replace(/^\\\\\?\\/, "")
    .replace(/\\/g, "/")
    .replace(/^([A-Z]):\//i, (_, drive) => `/mnt/${drive.toLowerCase()}/`);
}

function isWindowsHost() {
  const plat = window()?.platform;
  if (plat) return plat === "windows";
  return /^[A-Z]:[\\/]|^\\\\/i.test(String(appHome() ?? ""));
}

function matchProviderToken(value) {
  if (!value || typeof value !== "string") return null;
  const normalized = value.trim().replace(/\\/g, "/");
  if (/(?:^|\/)claude\/versions\/[0-9][^/]*$/i.test(normalized)) return "claude";
  const token = normalized.split("/").pop().replace(/\.(?:exe|cmd|bat|ps1|js|mjs)$/i, "");
  if (/^(?:codex|codex-[a-z0-9_.-]+)$/i.test(token)) return "codex";
  if (/^(?:claude|claude[-_\s]?code)$/i.test(token)) return "claude";
  if (/^(?:agy|antigravity(?:[-_\s]?cli)?)$/i.test(token)) return "antigravity";
  return null;
}

function inferProvider(fgName, fgExe, fgArgv, termArgv, hint) {
  for (const candidate of [fgName, fgExe, ...(Array.isArray(fgArgv) ? fgArgv : []), hint, ...(Array.isArray(termArgv) ? termArgv : [])]) {
    const found = matchProviderToken(candidate);
    if (found) return found;
  }
  return null;
}

function button(id, label, action, t) {
  return Button.new(id)
    .h(28)
    .px(10)
    .rounded(6)
    .flex_none()
    .cursor_pointer()
    .border_1()
    .border_color("#00000000")
    .hover(s => s.bg(t.hover))
    .focus(s => s.border_color(t.accent))
    .accessibility_label(label)
    .on_click(action);
}

export default class Usage extends View {
  init(_p, cx) {
    const p = props() ?? {};
    this.boundPane = typeof p.pane === "string" && p.pane ? p.pane : null;
    this.boundTerminal = typeof p.terminal === "string" && p.terminal ? p.terminal : null;
    this.providerHint = p.providerHint ?? null;
    this.paneTitle = p.paneTitle ?? null;
    this.paneCwd = p.paneCwd ?? null;
    this.pinned = p.sessionId && p.providerHint
      ? { provider: p.providerHint, sessionId: String(p.sessionId), transcriptPath: p.transcriptPath ?? null }
      : null;

    if (checking()) return;
    this.refreshSession(cx);
    if (!this.boundTerminal) return;
    cx.timer.every(12000, cx => {
      if (window()?.visible === false) { this.deferredRefresh = true; return; }
      this.refreshSession(cx);
    });
  }

  runCollector(args, machine = "") {
    const home = String(appHome() ?? "").replace(/^\\\\\?\\/, "");
    if (machine === "wsl") {
      const script = `${toWslPath(home)}/mods/cli-usage/usage.py`;
      return exec("python3", [script, ...args], { on: "wsl", timeout: 20000 });
    }
    if (isWindowsHost()) {
      const script = `${home.replace(/\//g, "\\")}\\mods\\cli-usage\\usage.py`;
      return exec("py.exe", ["-3", "-I", "-X", "utf8", script, ...args], { timeout: 120000 });
    }
    const script = `${home.replace(/\\/g, "/")}/mods/cli-usage/usage.py`;
    return exec("python3", [script, ...args], { timeout: 120000 });
  }

  refreshSession(cx) {
    if (this.sessionLoading) return;
    const target = this.boundTerminal;
    this.sessionError = null;
    if (!target) {
      this.session = { state: "missing-terminal" };
      cx.notify();
      return;
    }
    this.sessionLoading = true;
    cx.notify();
    cx.spawn(async cx => {
      try {
        const machine = target.includes("/") ? target.split("/")[0] : "";
        if (machine && machine !== "wsl" && !this.pinned) {
          this.terminalInfo = { machine, cwd: this.paneCwd, name: this.paneTitle };
          this.session = { state: "unsupported-host" };
          return;
        }
        const result = await hc(["get", "--json", target]);
        if (result.code !== 0) {
          if (this.pinned && this.session?.stats) {
            this.session = { ...this.session, liveState: "terminal-closed", sessionChanged: true, updatedAt: now() };
          } else {
            this.session = { state: "no-terminal" };
          }
          return;
        }
        const term = JSON.parse(result.stdout);
        const fg = term.foreground ?? null;
        const fgName = fg?.name ?? "";
        const fgExe = fg?.exe ?? fg?.path ?? (Array.isArray(fg?.argv) ? fg.argv[0] : "") ?? "";
        const cwd = fg?.cwd ?? term.cwd ?? this.paneCwd ?? "";
        const provider = inferProvider(fgName, fgExe, fg?.argv, term?.argv, this.providerHint);
        this.terminalInfo = { cwd, name: fgName, machine, provider };

        const query = {
          terminal: target,
          pane: this.boundPane,
          machine,
          pid: fg?.pid ?? null,
          processName: fgName,
          processExe: fgExe,
          providerHint: provider ?? this.providerHint,
          cwd,
          pinned: this.pinned,
        };
        const usage = await this.runCollector(["--session-query", JSON.stringify(query)], machine);
        if (usage.code !== 0) throw new Error("session collector failed");
        const parsed = JSON.parse(usage.stdout);
        if (parsed.state === "ready" && parsed.sessionId && !this.pinned) {
          this.pinned = {
            provider: parsed.provider,
            sessionId: parsed.sessionId,
            transcriptPath: parsed.transcriptPath ?? null,
          };
        }
        this.session = { ...parsed, updatedAt: now() };
      } catch {
        this.sessionError = "读取会话用量失败，请点击刷新重试";
      } finally {
        this.sessionLoading = false;
        cx.notify();
      }
    });
  }

  statusCard(message, t, tone = "muted") {
    const borderColor = tone === "error" ? t.blocked : tone === "warn" ? t.accent : t.border;
    const textColor = tone === "error" ? t.blocked : tone === "warn" ? t.foreground : t.muted;
    return v_flex().p(12).gap(4).rounded(8).border_1().border_color(borderColor).bg(t.surface)
      .child(div().text_size(12.5).text_color(textColor).child(message));
  }

  scopeInfo(id, label, stamp, t, detail) {
    return h_flex().id(id).min_w(0).gap(8).px(10).py(7).rounded(8).border_1().border_color(t.border).bg(t.surface).items_center()
      .child(div().id(id + "-label").min_w(0).flex_1().truncate().text_size(12).text_color(t.muted)
        .tooltip(detail ? `${label}\n${detail}` : label).child(label))
      .when(Boolean(stamp), row => row.child(div().id(id + "-time").flex_none().text_size(11)
        .text_color(t.dim).tooltip(stamp).child(stamp)));
  }

  tokenBreakdown(stats, t) {
    const known = Array.isArray(stats.known) ? stats.known : null;
    const totalRequests = stats.requests ?? 0;
    return v_flex().gap(5)
      .child(div().text_size(12.5).font_semibold().child("Token 构成"))
      .child(h_flex().gap(6).px(10).py(8).rounded(8).border_1().border_color(t.border).bg(t.surface)
        .children(stats.breakdown.map((value, i) => {
          const reported = known ? known[i] : totalRequests;
          const unavailable = totalRequests > 0 && reported === 0;
          const partial = totalRequests > 0 && reported > 0 && reported < totalRequests;
          const displayValue = unavailable ? "未上报" : compact(value);
          const pct = stats.total ? `${(100 * value / stats.total).toFixed(1)}%` : "0%";
          const subText = unavailable
            ? "来源未提供"
            : partial
              ? `${pct} · ${integer(reported)}/${integer(totalRequests)} 条上报`
              : pct;
          const tip = unavailable
            ? `${tokens[i]} · 当前来源未上报该字段（不计为 0）`
            : partial
              ? `${tokens[i]} · 已知 ${integer(value)} Token（${integer(reported)}/${integer(totalRequests)} 条请求提供）`
              : `${tokens[i]} · ${integer(value)} Token`;
          return v_flex().id("token-detail-" + i).flex_1().min_w(0).gap(2).tooltip(tip)
            .child(div().min_w(0).truncate().text_size(11).text_color(t.muted).child(tokens[i]))
            .child(div().min_w(0).truncate().text_size(unavailable ? 13 : 14).font_semibold()
              .text_color(unavailable ? t.dim : t.foreground).child(displayValue))
            .child(div().min_w(0).truncate().text_size(11).text_color(t.muted).child(subText));
        })));
  }

  costCard(stats, t) {
    const priced = stats.priced ?? 0;
    const totalReq = stats.requests ?? 0;
    const value = priced > 0 ? "$" + stats.cost.toFixed(2) : "—";
    const caption = priced === 0
      ? `价格表未覆盖（0 / ${integer(totalReq)} 条）`
      : priced < totalReq
        ? `部分覆盖 · ${integer(priced)} / ${integer(totalReq)} 条已计价`
        : `价格表覆盖 ${integer(priced)} / ${integer(totalReq)} 条`;
    const exact = priced === 0
      ? "当前价格表无匹配模型单价，未虚构费用"
      : priced < totalReq
        ? `仅统计有单价的 ${integer(priced)} 条请求（$${stats.cost.toFixed(4)}），其余 ${integer(totalReq - priced)} 条未含`
        : `$${stats.cost.toFixed(4)}（全部 ${integer(totalReq)} 条请求已覆盖）`;
    return this.metric("估算费用", value, caption, t, exact);
  }

  metric(title, value, caption, t, exact = value) {
    return v_flex().id("metric-" + title).flex_1().min_w(0).gap(3).p(10).rounded(8).border_1().border_color(t.border).bg(t.surface).tooltip(exact)
      .child(div().text_size(11.5).text_color(t.muted).truncate().child(title))
      .child(div().text_size(18).font_semibold().text_color(t.foreground).truncate().child(value))
      .child(div().id("metric-caption-" + title).min_w(0).text_size(11).text_color(t.muted)
        .truncate().tooltip(caption).child(caption));
  }

  ranking(title, items, t) {
    const maximum = Math.max(1, items[0]?.[1] ?? 0);
    return v_flex().flex_1().min_w(0).gap(5)
      .child(div().font_semibold().child(title))
      .children(items.map(([name, count], index) => v_flex().id(title + index).min_w(0).gap(2).tooltip(name + " · " + integer(count) + " Token")
        .child(h_flex().min_w(0).gap(6).text_size(12)
          .child(div().min_w(0).flex_1().truncate().child(name))
          .child(div().flex_none().text_color(t.muted).child(compact(count))))
        .child(h_flex().h(2).w_full().bg(t.border).rounded(1)
          .child(div().flex_1().h_full().when(count < maximum, el => el.flex_grow(count / maximum)).bg(t.accent).rounded(1))
          .when(count < maximum, el => el.child(div().flex_1().flex_grow(1 - count / maximum))))));
  }

  sessionDialog(t) {
    const session = this.session;
    const stats = session?.stats;
    const info = this.terminalInfo ?? {};
    const providerKey = this.pinned?.provider ?? session?.provider ?? info.provider ?? this.providerHint;
    const providerLabel = session?.providerLabel ?? providerNames[providerKey] ?? "对话窗格";
    const pinnedId = this.pinned?.sessionId ?? session?.sessionId ?? null;
    const cwd = session?.cwd || info.cwd || this.paneCwd || "";
    const hostLabel = info.machine === "wsl" ? "WSL" : (info.machine || "本机");
    const scopeParts = [
      `${hostLabel} · ${providerLabel}`,
      this.boundTerminal ? `终端 ${this.boundTerminal}` : null,
      pinnedId ? `会话 ${shortSession(pinnedId)}` : null,
      cwd ? shortName(cwd) : null,
    ].filter(Boolean);
    const scopeDetail = [
      this.boundPane ? `窗格: ${this.boundPane}` : null,
      this.boundTerminal ? `终端: ${this.boundTerminal}` : null,
      pinnedId ? `锁定会话 ID: ${pinnedId}` : null,
      cwd ? `目录: ${cwd}` : null,
    ].filter(Boolean).join("\n");
    const stamp = this.sessionLoading
      ? "正在同步…"
      : session?.updatedAt
        ? `${session.updatedAt} · 12s 自动刷新`
        : "";

    const hints = {
      "missing-terminal": "未绑定具体终端窗格，请从目标对话窗格标题栏点击「会话用量」打开。",
      "no-terminal": `绑定的终端（${this.boundTerminal ?? "未知"}）不存在或已关闭。`,
      "no-agent": `当前终端（${this.boundTerminal}）前台为 ${info.name || "Shell"}，未检测到运行中的对话代理。`,
      "unsupported-agent": `当前终端程序（${info.name || "未知"}）暂不支持会话用量统计。支持 Codex、Claude Code 与 Antigravity。`,
      "unsupported-host": `当前主机（${info.machine || "远端"}）暂不支持直接读取实时会话身份。`,
      "unsupported-host-codex": "Windows 本机 Codex 暂不支持实时会话绑定。",
      "unlinked": session?.reason || "未能唯一确认此终端对应的会话身份（已拒绝按目录或最新文件猜测）。若为无句柄的旧手工会话，请重新启动对话后再打开。",
      "ambiguous-session": session?.reason || "检测到多个候选会话流且无法唯一确认顶层会话，已中止绑定以避免串读其他对话。",
    };

    const switchedNotice = session?.sessionChanged
      ? session.liveState === "switched"
        ? `此终端已切换到新对话${session.liveSessionId ? `（${shortSession(session.liveSessionId)}）` : ""}，当前弹窗仍固定显示原锁定会话；如需查看新对话，请关闭后从窗格标题栏重新打开。`
        : session.liveState === "terminal-closed"
          ? "原绑定终端已关闭，当前保留已锁定会话的统计快照。"
          : "此终端前台对话已退出或变更，当前仍固定显示原锁定会话。"
      : null;

    return v_flex().id("session-dialog").size_full().min_h(0).p(14).gap(10).bg(t.popover).text_color(t.foreground).text_size(13)
      .child(h_flex().w_full().items_center().gap(8).flex_none()
        .child(h_flex().flex_1().min_w(0).gap(8).items_center()
          .child(div().text_size(16).font_semibold().child("会话用量"))
          .when(Boolean(providerKey), row => row.child(
            div().px(7).py(2).rounded(6).border_1().border_color(t.border).bg(t.surface)
              .text_size(11.5).text_color(t.accent).font_medium().child(providerLabel))))
        .child(button("session-refresh", "刷新会话用量", (_e, cx) => this.refreshSession(cx), t)
          .border_color(t.border).bg(t.surface).tooltip("刷新当前锁定的会话用量")
          .disabled(Boolean(this.sessionLoading))
          .child(this.sessionLoading ? "同步中…" : "刷新"))
        .child(button("session-close", "关闭", () => closeOverlay(props()?.overlay), t)
          .border_color(t.border).bg(t.surface).child("关闭")))
      .child(v_flex().id("session-content").flex_1().min_h(0).pr(2).gap(10).overflow_y_scrollbar()
        .child(this.scopeInfo("session-context", scopeParts.join(" · "), stamp, t, scopeDetail))
        .when(Boolean(switchedNotice), box => box.child(this.statusCard(switchedNotice, t, "warn")))
        .when(Boolean(this.sessionError), box => box.child(this.statusCard(
          this.sessionError + (stats ? "。当前显示上次读取结果。" : ""), t, "error")))
        .when(!stats && !this.sessionError, box => box.child(this.statusCard(
          this.sessionLoading ? "正在验证终端并读取锁定会话…" : hints[session?.state] ?? "等待会话数据", t)))
        .when(stats?.requests === 0 && !this.sessionError, box => box.child(
          this.statusCard("已锁定当前会话，暂未产生可统计的模型请求用量。", t)))
        .when(Boolean(stats?.requests), box => box
          .child(h_flex().gap(7)
            .child(this.metric("Token 总量", compact(stats.total), integer(stats.total) + " Token", t, integer(stats.total) + " Token"))
            .child(this.metric("请求数", integer(stats.requests), "已去重请求数", t))
            .child(this.costCard(stats, t)))
          .child(this.tokenBreakdown(stats, t))
          .when(stats.models.length > 0, content => content.child(this.ranking("本会话模型用量", stats.models, t).flex_none()))));
  }

  render(cx) {
    if (this.deferredRefresh && window()?.visible !== false && cx && !checking()) {
      this.deferredRefresh = false;
      this.refreshSession(cx);
    }
    return this.sessionDialog(theme());
  }
}
