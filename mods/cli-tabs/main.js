import { View, div, svg, image } from "gpui-kit";
import { Button, h_flex, ScrollHandle } from "gpui-base";
import { appHome, checking, exec, layout, openOverlay, panes, run, setShared, settings, shared, spaces, terminals, theme, window } from "herdr";
import { ALERT_HISTORY_KEY, appendAlertRecords, collectDesktopAlerts } from "./alert-history.js";

function find(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = find(child, id);
    if (found) return found;
  }
  return null;
}

const clean = s => (s ?? "").replace(/^[^\p{L}\p{N}\p{Ps}\p{Pi}]+/u, "").replace(/^\[ [!.] \] /, "").trim();

function label(tab, lead) {
  const prog = lead?.program?.name;
  const base = tab.named ? tab.name : prog ?? "Terminal";
  if (!lead?.program?.agent) return base;
  const live = clean(lead.title);
  const path = /^[~/]|^[A-Za-z]:\\/.test((lead.title ?? "").replace(/^[^\p{L}\p{N}~/]+/u, ""));
  const telling = live && live !== lead.terminal && live !== prog && !path && !live.includes("@") && live.toLowerCase() !== lead.program.key;
  return (tab.name === prog || !tab.named) && telling ? live : base;
}

export default class CliTabs extends View {
  init(_props, cx) {
    this.pressed = null;
    this.width = 0;
    this.tabWidths = new Map();
    this.scroll = ScrollHandle.new();
    try { this.panels = JSON.parse(localStorage.getItem("panels") ?? "{}"); } catch { this.panels = {}; }
    if (!this.panels || typeof this.panels !== "object" || Array.isArray(this.panels)) this.panels = {};
    this.swipe = { acc: 0, steps: 0, at: 0, last: 0 };
    if (!checking() && window()?.platform === "windows") {
      // A minimized window stops rendering but still receives Core snapshots.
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
      this.space = space.id; this.pending = null;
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

  render(cx) {
    this.desktopAlerts(cx);
    const t = theme();
    const space = spaces().find(p => p.active);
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
    const stop = (_e, cx) => cx.stop_propagation();
    const iconButton = (id, title, child, action) => Button.new(id)
      .size(27).px(0).flex_none().justify_center().rounded(6).cursor_pointer()
      .border_1().border_color("#00000000")
      .text_color(t.muted)
      .hover(s => s.bg(t.hover).text_color(t.foreground))
      .focus(s => s.border_color(t.accent).text_color(t.foreground))
      .accessibility_label(title)
      .tooltip(title)
      .on_mouse_down("left", stop)
      .on_click(action)
      .child(child);

    const compact = this.width > 0 && this.width < 560;
    const root = layout();
    const frame = find(root, "main")?.content?.pane;
    const allPanes = panes();
    const soloPane = frame?.header?.content?.mod === "cli-pane" && !frame.lone && shown[active]?.panes === 1
      ? allPanes.find(pane => pane.tab === selected && pane.terminal)
      : null;
    const item = (c, i) => {
      const lead = allPanes.find(p => p.tab === c.id && p.program?.agent) ?? allPanes.find(p => p.tab === c.id);
      const program = lead?.program;
      const name = label(c, lead);
      const display = c.zoomed ? `${name} · 最大化` : name;
      return h_flex().id(`tab-${c.id}`).h(32).px(10).gap(7).rounded(6).relative().items_center().flex_none().text_size(13).cursor_pointer()
        .on_size_change((size, cx) => {
          const width = Math.ceil(size.width / zoom);
          if (width > 0 && this.tabWidths.get(c.id) !== width) {
            this.tabWidths.set(c.id, width);
            if (active >= 0 && i <= active) this.scroll.scroll_to_item(active);
            cx.notify();
          }
        })
        .bg(c.active ? t.selected : t.chrome)
        .text_color(c.active ? t.foreground : t.muted)
        .hover(s => s.bg(c.active ? t.selected : t.hover).text_color(t.foreground))
        .tooltip(display)
        .on_mouse_down("left", (e, cx) => {
          cx.stop_propagation();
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
        .on_mouse_down("right", (_e, cx) => {
          cx.stop_propagation();
          openOverlay({ mod: "menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: c.id, space: space.id } } });
        })
        .when(c.active, el => el.child(
          div().absolute().left(9).right(9).bottom(0).h(2).rounded(1).bg(t.accent)))
        .when(Boolean(program?.icon), el => el.child(program.tint ? svg(program.icon).size(14).text_color(c.active ? t.foreground : t.muted) : image(program.icon).size(14)))
        .child(div().max_w(compact ? 132 : 190).truncate().when(c.active, el => el.font_semibold()).child(display))
        .when(c.status === "working", el => el.child(svg("mods/workspace-chrome/spinner.svg").size(12).flex_none().text_color(t.working).spin(900)))
        .when(c.status === "blocked" || c.status === "done", el => el.child(div().size(6).rounded(3).flex_none().bg(t[c.status])))
        .when(c.active, el => el.child(div().id(`close-${c.id}`).size(20).rounded(4).flex_none().flex().items_center().justify_center()
          .text_color(t.dim).hover(s => s.bg(t.hover).text_color(t.foreground)).tooltip("关闭标签页")
          .on_mouse_down("left", stop)
          .on_click((_e, cx) => { cx.stop_propagation(); run("tab.close", { id: c.id }); })
          .child(svg("mods/pane/close.svg").size(11))));
    };

    const sidebar = find(root, "sidebar"), w = window();
    const lightsPadding = w?.platform === "macos" && w.titlebar === "none" && !w.fullscreen && root?.traffic_lights
      ? Math.max(10, (root.traffic_lights[0] + 64) / (settings()?.zoom || 1) - (sidebar?.hidden ? 0 : sidebar?.size?.px ?? 0))
      : 10;
    const panel = find(root, "panel"), body = find(root, "panel-body");
    const enabled = shared("workspace.panels") ?? ["files", "changes"];
    this.syncPanel(space, panel, body, enabled);

    const panelButton = (id, text, tip, glyph) => {
      const on = Boolean(panel && !panel.hidden && body?.active === id);
      return Button.new(`panel-${id}`)
        .h(27).px(compact ? 0 : 9).rounded(6).flex_none().cursor_pointer()
        .when(compact, el => el.w(27).justify_center())
        .border_1().border_color("#00000000")
        .bg(on ? t.selected : "#00000000")
        .text_color(on ? t.foreground : t.muted)
        .hover(s => s.bg(on ? t.selected : t.hover).text_color(t.foreground))
        .focus(s => s.border_color(t.accent))
        .selected(on)
        .accessibility_label(tip)
        .tooltip(tip)
        .on_mouse_down("left", stop)
        .on_click(() => {
          if (on) run("layout.hide", { id: "panel" });
          else { run("layout.select", { stack: "panel-body", child: id }); run("layout.show", { id: "panel" }); }
        })
        .child(h_flex().gap(5).items_center().text_size(12).when(on, row => row.font_medium())
          .child(svg(glyph).size(14))
          .when(!compact, row => row.child(text)));
    };

    const hasPanels = enabled.includes("files") || enabled.includes("changes");
    return h_flex().size_full().min_w(0).px(10).pl(lightsPadding).gap(4).items_center().bg(t.chrome).border_b(1).border_color(t.border)
      .on_mouse_up("left", () => { this.pressed = null; })
      .on_size_change((size, cx) => {
        const width = Math.round(size.width / zoom);
        if (width !== this.width) {
          this.width = width;
          cx.notify();
        }
      })
      .on_scroll_wheel(e => this.wheel(e))
      .child(h_flex().id("tab-scroll").w(tabStripWidth).flex_initial().min_w(0).h_full().items_center().gap(4)
        .overflow_x_scrollbar().mode("hover").track_scroll(this.scroll)
        .on_size_change((_size, cx) => { if (active >= 0) { this.scroll.scroll_to_item(active); cx.notify(); } })
        .children(shown.map(item)))
      .child(iconButton("tab-new", "新建标签页或启动代理", svg("mods/workspace-chrome/plus.svg").size(16),
        () => openOverlay({ mod: "new-menu", kind: "popup", width: 250, height: 512 })))
      .child(div().flex_1().min_w(32).h_full())
      .when(Boolean(soloPane), el => el.child(iconButton("solo-pane-tools", "会话工具 · 用量、T3 和拆分",
        h_flex().gap(3).items_center().children([0, 1, 2].map(() => div().size(3).rounded_full().bg(t.muted))),
        () => openOverlay({
          mod: "cli-pane", kind: "popup", width: 270, height: 118,
          props: { mode: "tools", pane: soloPane.pane },
        }))))
      .when(hasPanels, el => el.child(h_flex().flex_none().items_center().gap(2).p(2).rounded(7).bg(t.surface)
        .when(enabled.includes("files"), row => row.child(panelButton("files", "文件", "切换文件浏览面板", "mods/files/file.svg")))
        .when(enabled.includes("changes"), row => row.child(panelButton("changes", "变更", "切换 Git 变更面板", "mods/changes/changes.svg")))))
      .when(Boolean(w?.buttons), el => el
        .child(div().w(1).h(16).mx(2).flex_none().bg(t.border))
        .child(iconButton("minimize", "最小化窗口", w.platform === "windows" ? svg("mods/tabs/win-min.svg").size(15) : "−", () => run("window.minimize")))
        .child(iconButton("maximize", w.maximized ? "还原窗口" : "最大化窗口", w.platform === "windows" ? svg(`mods/tabs/${w.maximized ? "win-restore" : "win-max"}.svg`).size(15) : "□", () => run("window.maximize")))
        .child(iconButton("close-window", "关闭窗口", w.platform === "windows" ? svg("mods/tabs/win-close.svg").size(15) : svg("mods/pane/close.svg").size(13), () => run("window.close"))));
  }
}
