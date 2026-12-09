import { View, div, svg, image } from "gpui-kit";
import { ScrollHandle, h_flex, v_flex } from "gpui-base";
import { appHome, checking, closeOverlay, exec, layout, openOverlay, panes, props, run, setShared, settings, shared, spaces, terminals, theme, window } from "herdr";
import { ALERT_HISTORY_KEY, appendAlertRecords, collectDesktopAlerts } from "./alert-history.js";

const MODE_KEY = "cli-tabs.viewMode";
const stop = (_e, cx) => cx.stop_propagation();

function find(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = find(child, id);
    if (found) return found;
  }
  return null;
}

function kubaiUi(name, size = 14) {
  const dark = settings()?.dark !== false;
  return image(`mods/cli-projects/icons/${dark ? "ui-dark" : "ui-light"}/${name}.svg`).w(size).h(size).flex_none();
}

const clean = s => (s ?? "").replace(/^[^\p{L}\p{N}\p{Ps}\p{Pi}]+/u, "").replace(/^\[ [!.] \] /, "").trim();

function label(tab, lead) {
  const prog = lead?.program?.name;
  const named = tab.named && String(tab.name ?? "").trim();
  const base = named || prog || "Terminal";
  if (!lead?.program?.agent) return base;
  const live = clean(lead.title);
  const path = /^[~/]|^[A-Za-z]:\\/.test((lead.title ?? "").replace(/^[^\p{L}\p{N}~/]+/u, ""));
  const telling = live && live !== lead.terminal && live !== prog && !path && !live.includes("@") && live.toLowerCase() !== lead.program.key;
  return (tab.name === prog || !named) && telling ? live : base;
}

function classifyTab(tab, lead) {
  if (lead?.mod === "cli-quota") return { key: "mod-quota", label: "额度", kubai: "gauge", order: 80 };
  if (lead?.mod === "insights") return { key: "mod-insights", label: "Insights", kubai: "chart-bar", order: 81 };
  if (lead?.mod) return { key: `mod-${lead.mod}`, label: tab.name || lead.mod, kubai: "layers", order: 82 };

  const pKey = (lead?.program?.key ?? "").toLowerCase();
  const pName = (lead?.program?.name ?? "").toLowerCase();
  if (pKey.includes("codex") || pName.includes("codex")) {
    return { key: "codex", label: "Codex", program: lead.program, order: 10 };
  }
  if (pKey.includes("claude") || pName.includes("claude")) {
    return { key: "claude", label: "Claude", program: lead.program, order: 20 };
  }
  if (pKey.includes("agy") || pKey.includes("antigravity") || pName.includes("antigravity")) {
    return { key: "agy", label: "AGY", program: lead.program, order: 30 };
  }
  if (lead?.program?.agent) {
    return { key: `agent-${pKey || pName || "ai"}`, label: lead.program.name || "Agent", program: lead.program, order: 40 };
  }
  return { key: "shell", label: "终端", kubai: "terminal", order: 60 };
}

function clusterGlyph(meta, active, t, size = 14) {
  if (meta.kubai) return kubaiUi(meta.kubai, size);
  const p = meta.program;
  if (p?.icon) {
    return p.tint
      ? svg(p.icon).size(size).flex_none().text_color(active ? t.foreground : t.muted)
      : image(p.icon).w(size).h(size).flex_none();
  }
  return kubaiUi("terminal", size);
}

function statusBadge(status, t) {
  if (status === "working") return svg("mods/workspace-chrome/spinner.svg").size(12).flex_none().text_color(t.working).spin(900);
  if (status === "blocked") {
    return div().size(14).rounded(4).flex_none().flex().items_center().justify_center()
      .bg(t.blocked + "28").text_size(10).font_bold().text_color(t.blocked).child("!");
  }
  if (status === "done") return div().size(6).rounded_full().flex_none().bg(t.done);
  return null;
}

const STATUS_TITLE = { blocked: "待确认", working: "运行中", done: "已完成", idle: "空闲" };

function buildClusters(shown, allPanes) {
  const map = new Map();
  const entries = shown.map(tab => {
    const lead = allPanes.find(p => p.tab === tab.id && p.program?.agent) ?? allPanes.find(p => p.tab === tab.id);
    const name = label(tab, lead);
    const display = tab.zoomed ? `${name} · 最大化` : name;
    const meta = classifyTab(tab, lead);
    return { tab, lead, display, meta };
  });

  for (const item of entries) {
    if (!map.has(item.meta.key)) {
      map.set(item.meta.key, { key: item.meta.key, meta: item.meta, items: [], blocked: 0, working: 0, hasActive: false });
    }
    const c = map.get(item.meta.key);
    c.items.push(item);
    if (item.tab.status === "blocked") c.blocked += 1;
    if (item.tab.status === "working") c.working += 1;
    if (item.tab.active) c.hasActive = true;
  }

  return {
    entries,
    clusters: Array.from(map.values()).sort((a, b) => a.meta.order - b.meta.order),
  };
}

export default class CliTabs extends View {
  init(_props, cx) {
    this.pressed = null;
    this.width = 0;
    this.tabWidths = new Map();
    this.scroll = ScrollHandle.new();
    this.clusterScroll = ScrollHandle.new();
    const p = props() ?? {};
    if (p.mode === "cluster-pop") return;

    try { this.panels = JSON.parse(localStorage.getItem("panels") ?? "{}"); } catch { this.panels = {}; }
    if (!this.panels || typeof this.panels !== "object" || Array.isArray(this.panels)) this.panels = {};
    this.swipe = { acc: 0, steps: 0, at: 0, last: 0 };
    if (!checking() && window()?.platform === "windows") {
      cx.timer.every(1000, timerCx => {
        if (window()?.visible === false) this.desktopAlerts(timerCx);
      });
    }
  }

  wheel(e) {
    if (e.delta_lines) {
      if (e.delta_lines.y) run(e.delta_lines.y > 0 ? "tab.prev" : "tab.next");
      return;
    }
    const s = this.swipe, now = Date.now();
    if (e.touch_phase === "started" || now - s.at > 250 || e.delta.y * s.acc < 0) Object.assign(s, { acc: 0, steps: 0 });
    s.at = now;
    s.acc += e.delta.y;
    const need = s.steps ? 60 : 20;
    if (Math.abs(s.acc) < need || now - s.last < 100) return;
    s.acc -= Math.sign(s.acc) * need;
    s.steps++;
    s.last = now;
    run(e.delta.y > 0 ? "tab.prev" : "tab.next");
  }

  syncPanel(space, panel, body, enabled) {
    if (!space || !panel) return;
    const now = panel.hidden ? null : body?.active ?? null;
    if (space.id !== this.space) {
      const first = this.space === undefined;
      this.space = space.id;
      this.pending = null;
      if (!(first && !(space.id in this.panels))) {
        const stored = this.panels[space.id] ?? null, want = enabled.includes(stored) ? stored : null;
        if (want !== now) {
          this.pending = { want, until: Date.now() + 1000 };
          if (want) { run("layout.select", { stack: "panel-body", child: want }); run("layout.show", { id: "panel" }); }
          else run("layout.hide", { id: "panel" });
          return;
        }
      }
    }
    if (this.pending) {
      if (this.pending.want !== now && Date.now() < this.pending.until) return;
      this.pending = null;
    }
    if (this.panels[space.id] === now) return;
    this.panels[space.id] = now;
    localStorage.setItem("panels", JSON.stringify(this.panels));
  }

  desktopAlerts(cx) {
    if (checking() || window()?.platform !== "windows") return;
    const shown = new Set(panes().map(pane => pane.terminal));
    const { statuses, transitions } = collectDesktopAlerts(this.alertStatuses, terminals(), shown);
    this.alertStatuses = statuses;
    if (transitions.length === 0) return;
    setShared(
      ALERT_HISTORY_KEY,
      appendAlertRecords(shared(ALERT_HISTORY_KEY), transitions.map(item => item.record)),
    );
    const script = `${appHome().replace(/^\\\\\?\\/, "")}/mods/cli-tabs/windows-alert.ps1`;
    for (const item of transitions) {
      cx.spawn(async () => {
        try {
          const args = [
            "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
            "-File", script,
            "-Alert", item.alert,
            "-AgentLabel", `Herdr · ${item.toastLabel}`,
          ];
          if (item.record?.terminal) args.push("-Terminal", item.record.terminal);
          const result = await exec("powershell.exe", args, { timeout: 6000 });
          if (result.code !== 0) console.warn("Herdr desktop notification failed", result.code);
        } catch (error) {
          console.warn("Herdr desktop notification failed", String(error));
        }
      });
    }
  }

  renderClusterPopup(p, t) {
    const space = spaces().find(s => s.id === p.spaceId) ?? spaces().find(s => s.active);
    const shown = space?.tabs ?? [];
    const { clusters } = buildClusters(shown, panes());
    const cluster = clusters.find(c => c.key === p.clusterKey);
    const overlay = p.overlay;

    if (!cluster) {
      return v_flex().size_full().p(12).items_center().justify_center().bg(t.popover)
        .child(div().text_size(12).text_color(t.muted).child("该分组下已无打开会话"));
    }

    const groups = ["blocked", "working", "done", "idle"]
      .map(st => ({ st, items: cluster.items.filter(it => (it.tab.status || "idle") === st) }))
      .filter(g => g.items.length > 0);

    const rows = [];
    for (const g of groups) {
      const col = g.st === "idle" ? t.dim : (t[g.st] ?? t.dim);
      rows.push(h_flex().px(8).pt(rows.length ? 6 : 2).pb(2).gap(5).items_center()
        .child(div().size(5).rounded_full().bg(col))
        .child(div().text_size(10.5).font_semibold().text_color(col).child(`${STATUS_TITLE[g.st]}（${g.items.length}）`)));

      for (const it of g.items) {
        const c = it.tab;
        rows.push(h_flex().id(`pop-tab-${c.id}`).w_full().min_h(32).px(8).py(4).gap(7).rounded(6).items_center().cursor_pointer()
          .bg(c.active ? t.selected : "#00000000")
          .hover(s => s.bg(c.active ? t.selected : t.hover))
          .on_mouse_down("left", stop)
          .on_click(() => {
            run("tab.select", { id: c.id });
            if (overlay) closeOverlay(overlay);
          })
          .on_mouse_down("right", (_e, cx) => {
            cx.stop_propagation();
            if (overlay) closeOverlay(overlay);
            openOverlay({ mod: "menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: c.id, space: space.id } } });
          })
          .child(clusterGlyph(cluster.meta, c.active, t, 14))
          .child(div().flex_1().min_w(0).truncate().text_size(12.5)
            .when(c.active, el => el.font_semibold())
            .text_color(c.active ? t.foreground : t.muted)
            .child(it.display))
          .when(Boolean(statusBadge(c.status, t)), el => el.child(statusBadge(c.status, t)))
          .child(div().id(`pop-close-${c.id}`).size(22).flex_none().flex().items_center().justify_center().rounded(5).cursor_pointer()
            .text_color(t.muted).hover(s => s.bg(t.raised).text_color(t.foreground))
            .tooltip("关闭会话")
            .on_mouse_down("left", stop)
            .on_click((_e, cx) => {
              cx.stop_propagation();
              run("tab.close", { id: c.id });
              if (cluster.items.length <= 1 && overlay) closeOverlay(overlay);
            })
            .child(svg("mods/pane/close.svg").size(11))));
      }
    }

    return v_flex().id(`cluster-pop-${cluster.key}`).size_full().p(6).gap(2)
      .bg(t.popover).text_color(t.foreground)
      .child(h_flex().w_full().flex_none().px(8).py(6).mb(3).justify_between().items_center().border_b(1).border_color(t.border)
        .child(h_flex().items_center().gap(6)
          .child(clusterGlyph(cluster.meta, true, t, 15))
          .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child(`${cluster.meta.label} 会话`)))
        .child(div().px(6).py(1).rounded(99).bg(t.raised).text_size(10.5).text_color(t.dim).child(`${cluster.items.length} 个`)))
      .child(v_flex().id("cluster-pop-scroll").flex_1().min_h(0).gap(2).overflow_y_scrollbar().children(rows));
  }

  renderClusterBar(shown, activeIdx, space, allPanes, compact, t) {
    const { entries, clusters } = buildClusters(shown, allPanes);
    const activeEntry = entries[activeIdx] ?? entries[0] ?? null;

    const clusterPills = clusters.map(cluster => {
      const single = cluster.items.length === 1;
      const borderCol = cluster.blocked > 0 ? t.blocked : cluster.hasActive ? t.accent : t.border;
      const tip = single
        ? `${cluster.items[0].display}（点击切换）`
        : `${cluster.meta.label}（${cluster.items.length} 个会话，点击展开切换）`;

      return h_flex().id(`cluster-${cluster.key}`).h(30).px(9).gap(6).rounded(8).flex_none().items_center().cursor_pointer()
        .border_1().border_color(borderCol)
        .bg(cluster.hasActive ? t.selected : t.surface)
        .text_color(cluster.hasActive ? t.foreground : t.muted)
        .hover(s => s.bg(cluster.hasActive ? t.selected : t.hover).text_color(t.foreground))
        .tooltip(tip)
        .on_mouse_down("left", (e, cx) => {
          cx.stop_propagation();
          this.lastClusterPos = e.position ?? null;
        })
        .on_click(() => {
          if (single) {
            run("tab.select", { id: cluster.items[0].tab.id });
            return;
          }
          const estHeight = Math.min(390, Math.max(120, 62 + cluster.items.length * 36 + 38));
          const pos = this.lastClusterPos;
          openOverlay({
            mod: "cli-tabs",
            kind: "popup",
            width: 316,
            height: estHeight,
            at: pos ? { x: Math.max(12, pos.x - 40), y: pos.y + 18 } : undefined,
            props: { mode: "cluster-pop", clusterKey: cluster.key, spaceId: space.id },
          });
        })
        .child(clusterGlyph(cluster.meta, cluster.hasActive, t, 14))
        .child(div().text_size(12).whitespace_nowrap().when(cluster.hasActive, el => el.font_semibold()).child(cluster.meta.label))
        .when(!single, el => el.child(div().text_size(11).text_color(t.dim).child(`×${cluster.items.length}`)))
        .when(cluster.blocked > 0, el => el.child(h_flex().items_center().gap(3)
          .child(div().size(6).rounded_full().bg(t.blocked))
          .child(div().text_size(11).font_semibold().text_color(t.blocked).child(String(cluster.blocked)))))
        .when(cluster.working > 0, el => el.child(h_flex().items_center().gap(3)
          .child(svg("mods/workspace-chrome/spinner.svg").size(11).flex_none().text_color(t.working).spin(900))
          .when(cluster.working > 1, num => num.child(div().text_size(11).text_color(t.working).child(String(cluster.working))))));
    });

    const stepBtn = (id, glyph, tip, cmd) =>
      div().id(id).size(22).flex_none().flex().items_center().justify_center().rounded(5).cursor_pointer()
        .text_color(t.muted).hover(s => s.bg(t.hover).text_color(t.foreground))
        .tooltip(tip)
        .on_mouse_down("left", stop)
        .on_click(() => run(cmd))
        .child(div().text_size(13).child(glyph));

    const focusSlot = activeEntry
      ? h_flex().id("t3-focus-slot").flex_1().min_w(compact ? 96 : 140).h(30).pl(9).pr(4).gap(6).rounded(8).items_center()
          .bg(t.background).border_1().border_color(activeEntry.tab.status === "blocked" ? t.blocked : t.border)
          .tooltip(`${activeEntry.display}（双击重命名，右键打开标签菜单）`)
          .on_mouse_down("left", (e, cx) => {
            cx.stop_propagation();
            if (e.click_count === 2) run("tab.rename", { id: activeEntry.tab.id });
          })
          .on_mouse_down("right", (_e, cx) => {
            cx.stop_propagation();
            openOverlay({ mod: "menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: activeEntry.tab.id, space: space.id } } });
          })
          .child(clusterGlyph(activeEntry.meta, true, t, 14))
          .child(div().flex_1().min_w(0).truncate().text_size(12.5).font_semibold().text_color(t.foreground).child(activeEntry.display || activeEntry.meta.label))
          .when(Boolean(statusBadge(activeEntry.tab.status, t)), el => el.child(statusBadge(activeEntry.tab.status, t)))
          .when(shown.length > 1, el => el
            .child(div().flex_none().text_size(11).text_color(t.dim).child(`${activeIdx + 1}/${shown.length}`))
            .child(stepBtn("t3-prev", "‹", "上一个会话", "tab.prev"))
            .child(stepBtn("t3-next", "›", "下一个会话", "tab.next")))
          .child(div().id("t3-close-active").size(22).flex_none().flex().items_center().justify_center().rounded(5).cursor_pointer()
            .text_color(t.muted).hover(s => s.bg(t.hover).text_color(t.foreground)).tooltip("关闭当前标签页")
            .on_mouse_down("left", stop)
            .on_click((_e, cx) => { cx.stop_propagation(); run("tab.close", { id: activeEntry.tab.id }); })
            .child(svg("mods/pane/close.svg").size(12)))
      : div().flex_1().min_w(32).h_full();

    return h_flex().flex_1().min_w(0).items_center().gap(6).overflow_hidden()
      .when(clusters.length > 0, el => el.child(h_flex().id("t3-cluster-scroll").flex_initial().min_w(0).h_full().items_center().gap(5)
        .overflow_x_scrollbar().mode("hover").track_scroll(this.clusterScroll)
        .children(clusterPills)))
      .child(focusSlot);
  }

  render(cx) {
    const t = theme();
    const p = props() ?? {};
    if (p.mode === "cluster-pop") return this.renderClusterPopup(p, t);

    this.desktopAlerts(cx);
    const space = spaces().find(s => s.active);
    const shown = space?.tabs ?? [];
    const active = shown.findIndex(tab => tab.active);
    const selected = shown[active]?.id;
    if (space?.id !== this.measuredSpace) {
      this.tabWidths.clear();
      this.measuredSpace = space?.id;
    }
    const zoom = Number(settings()?.zoom) || 1;
    const tabStripWidth = shown.reduce((sum, tab) => sum + (this.tabWidths.get(tab.id) ?? 150), 0)
      + Math.max(0, shown.length - 1) * 4;
    if (selected !== this.selected || active !== this.selectedIndex) {
      this.selected = selected;
      this.selectedIndex = active;
      if (active >= 0) this.scroll.scroll_to_item(active);
    }

    // Use div().id(...) + stop_propagation on mouse_down inside window_drag: true (matching official tabs/main.js).
    const iconButton = (id, title, child, action) =>
      div().id(id).size(27).flex_none().flex().items_center().justify_center().rounded(6).cursor_pointer()
        .text_color(t.muted)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .tooltip(title)
        .on_mouse_down("left", stop)
        .on_click(action)
        .child(child);

    const compact = this.width > 0 && this.width < 600;
    const root = layout();
    const frame = find(root, "main")?.content?.pane;
    const allPanes = panes();
    const soloPane = frame?.header?.content?.mod === "cli-pane" && !frame.lone && shown[active]?.panes === 1
      ? allPanes.find(pane => pane.tab === selected && pane.terminal)
      : null;

    const flatMode = shared(MODE_KEY) === "flat";

    const flatItem = (c, i) => {
      const lead = allPanes.find(pane => pane.tab === c.id && pane.program?.agent) ?? allPanes.find(pane => pane.tab === c.id);
      const meta = classifyTab(c, lead);
      const name = label(c, lead);
      const display = c.zoomed ? `${name} · 最大化` : name;
      return h_flex().id(`tab-${c.id}`).h(31).px(9).gap(6).rounded(7).relative().items_center().flex_none().text_size(12.5).cursor_pointer()
        .on_size_change((size, sizeCx) => {
          const width = Math.ceil(size.width / zoom);
          if (width > 0 && this.tabWidths.get(c.id) !== width) {
            this.tabWidths.set(c.id, width);
            if (active >= 0 && i <= active) this.scroll.scroll_to_item(active);
            sizeCx.notify();
          }
        })
        .border_1().border_color(c.status === "blocked" ? t.blocked : c.active ? t.border : "#00000000")
        .bg(c.active ? t.selected : t.chrome)
        .text_color(c.active ? t.foreground : t.muted)
        .hover(s => s.bg(c.active ? t.selected : t.hover).text_color(t.foreground))
        .tooltip(display)
        .on_mouse_down("left", (e, downCx) => {
          downCx.stop_propagation();
          this.pressed = i;
          if (e.click_count === 2) run("tab.rename", { id: c.id });
        })
        .on_mouse_up("left", () => {
          const from = this.pressed;
          this.pressed = null;
          if (from !== null && from !== i && shown[from]) {
            run("tab.move", { id: shown[from].id, index: space.tabs.findIndex(x => x.id === c.id) + 1 });
          } else {
            run("tab.select", { id: c.id });
          }
        })
        .on_mouse_down("right", (_e, rightCx) => {
          rightCx.stop_propagation();
          openOverlay({ mod: "menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: c.id, space: space.id } } });
        })
        .when(c.active, el => el.child(div().absolute().left(8).right(8).bottom(0).h(2).rounded(1).bg(t.accent)))
        .child(clusterGlyph(meta, c.active, t, 14))
        .child(div().max_w(compact ? 116 : 168).truncate().when(c.active, el => el.font_semibold()).child(display))
        .when(Boolean(statusBadge(c.status, t)), el => el.child(statusBadge(c.status, t)))
        .child(div().id(`close-${c.id}`).size(20).rounded(4).flex_none().flex().items_center().justify_center()
          .text_color(c.active ? t.muted : t.dim).hover(s => s.bg(t.hover).text_color(t.foreground)).tooltip("关闭标签页")
          .on_mouse_down("left", stop)
          .on_click((_e, clickCx) => { clickCx.stop_propagation(); run("tab.close", { id: c.id }); })
          .child(svg("mods/pane/close.svg").size(11)));
    };

    const sidebar = find(root, "sidebar"), w = window();
    const lightsPadding = w?.platform === "macos" && w.titlebar === "none" && !w.fullscreen && root?.traffic_lights
      ? Math.max(10, (root.traffic_lights[0] + 64) / (settings()?.zoom || 1) - (sidebar?.hidden ? 0 : sidebar?.size?.px ?? 0))
      : 10;
    const panel = find(root, "panel"), body = find(root, "panel-body");
    const enabled = shared("workspace.panels") ?? ["files", "changes"];
    this.syncPanel(space, panel, body, enabled);

    const panelButton = (id, text, tip, kubaiName) => {
      const on = Boolean(panel && !panel.hidden && body?.active === id);
      return h_flex().id(`panel-${id}`).h(26).px(compact ? 0 : 8).gap(5).rounded(6).flex_none().items_center().justify_center().cursor_pointer()
        .when(compact, el => el.w(26))
        .bg(on ? t.selected : "#00000000")
        .text_color(on ? t.foreground : t.muted)
        .hover(s => s.bg(on ? t.selected : t.hover).text_color(t.foreground))
        .tooltip(tip)
        .on_mouse_down("left", stop)
        .on_click(() => {
          if (on) run("layout.hide", { id: "panel" });
          else { run("layout.select", { stack: "panel-body", child: id }); run("layout.show", { id: "panel" }); }
        })
        .child(kubaiUi(kubaiName, 14))
        .when(!compact, row => row.child(div().text_size(11.8).when(on, el => el.font_medium()).child(text)));
    };

    const hasPanels = enabled.includes("files") || enabled.includes("changes");

    return h_flex().size_full().min_w(0).px(10).pl(lightsPadding).gap(5).items_center().bg(t.chrome).border_b(1).border_color(t.border)
      .on_mouse_up("left", () => { this.pressed = null; })
      .on_size_change((size, sizeCx) => {
        const width = Math.round(size.width / zoom);
        if (width !== this.width) {
          this.width = width;
          sizeCx.notify();
        }
      })
      .on_scroll_wheel(e => this.wheel(e))
      .when(flatMode, el => el
        .child(h_flex().id("tab-scroll").w(tabStripWidth).flex_initial().min_w(0).h_full().items_center().gap(4)
          .overflow_x_scrollbar().mode("hover").track_scroll(this.scroll)
          .on_size_change((_size, sizeCx) => { if (active >= 0) { this.scroll.scroll_to_item(active); sizeCx.notify(); } })
          .children(shown.map(flatItem)))
        .child(div().flex_1().min_w(20).h_full()))
      .when(!flatMode, el => el.child(this.renderClusterBar(shown, active, space, allPanes, compact, t)))
      .when(shown.length >= 2, el => el.child(h_flex().id("t3-mode-toggle").h(26).px(8).flex_none().items_center().justify_center().rounded(6).cursor_pointer()
        .border_1().border_color(t.border).bg(t.surface).text_color(t.muted).text_size(11.5)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .tooltip(flatMode ? "切回 T3 品牌聚类视图" : "临时展开为平铺标签")
        .on_mouse_down("left", stop)
        .on_click(() => setShared(MODE_KEY, flatMode ? "cluster" : "flat"))
        .child(flatMode ? "聚类" : "平铺")))
      .child(iconButton("tab-new", "新建标签页或启动代理", kubaiUi("circle-plus", 16),
        () => openOverlay({ mod: "new-menu", kind: "popup", width: 250, height: 512 })))
      .when(Boolean(soloPane), el => el.child(iconButton("solo-pane-tools", "会话工具 · 用量、T3 和拆分",
        h_flex().gap(3).items_center().children([0, 1, 2].map(() => div().size(3).rounded_full().bg(t.muted))),
        () => openOverlay({
          mod: "cli-pane", kind: "popup", width: 270, height: 118,
          props: { mode: "tools", pane: soloPane.pane },
        }))))
      .when(hasPanels, el => el.child(h_flex().flex_none().items_center().gap(2).p(2).rounded(7).bg(t.surface).border_1().border_color(t.border)
        .when(enabled.includes("files"), row => row.child(panelButton("files", "文件", "切换文件浏览面板", "file-code")))
        .when(enabled.includes("changes"), row => row.child(panelButton("changes", "变更", "切换 Git 变更面板", "git-branch")))))
      .when(Boolean(w?.buttons), el => el
        .child(div().w(1).h(16).mx(2).flex_none().bg(t.border))
        .child(iconButton("minimize", "最小化窗口", w.platform === "windows" ? svg("mods/tabs/win-min.svg").size(15) : "−", () => run("window.minimize")))
        .child(iconButton("maximize", w.maximized ? "还原窗口" : "最大化窗口", w.platform === "windows" ? svg(`mods/tabs/${w.maximized ? "win-restore" : "win-max"}.svg`).size(15) : "□", () => run("window.maximize")))
        .child(iconButton("close-window", "关闭窗口", w.platform === "windows" ? svg("mods/tabs/win-close.svg").size(15) : svg("mods/pane/close.svg").size(13), () => run("window.close"))));
  }
}
