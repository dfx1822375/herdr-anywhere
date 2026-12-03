import { View, div, svg, image } from "gpui-kit";
import { Button, h_flex, v_flex } from "gpui-base";
import { closeOverlay, exec, home, layout, notify, openOverlay, panes, props, run, settings, terminals, theme } from "herdr";

const T3_SYNC_WRAPPER = 'exec "$HOME/.local/bin/herdr-t3-sync" "$@"';

function localWslAddress(address) {
  if (!address || typeof address !== "string") return "";
  if (address.startsWith("wsl/")) return address.slice(4);
  return "";
}

function paneFrame(node) {
  if (!node || node.hidden) return null;
  if (node.content?.tab && node.content.pane) return node.content.pane;
  let children = node.children ?? [];
  if (node.type === "stack") {
    const visible = children.filter(child => !child.hidden);
    children = [visible.find(child => child.id === node.active) ?? visible[0]];
  }
  for (const child of children) {
    const frame = paneFrame(child);
    if (frame) return frame;
  }
  return null;
}

function icon(program, size, color) {
  if (!program?.icon) return null;
  return program.tint
    ? svg(program.icon).size(size).flex_none().text_color(color)
    : image(program.icon).w(size).h(size).flex_none();
}

function folder(cwd) {
  if (!cwd) return "";
  const h = home();
  return cwd === h ? "~" : cwd.startsWith(h + "/") ? "~" + cwd.slice(h.length) : cwd;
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

export function detectPaneProvider(pane, terminal) {
  if (!pane?.terminal) return null;
  const direct = [
    pane.app,
    pane.program?.key,
    pane.program?.name,
    terminal?.report?.app,
    terminal?.program?.key,
    terminal?.program?.name,
  ];
  for (const item of direct) {
    const found = matchProviderToken(item);
    if (found) return found;
  }
  if (!pane.program?.shell) {
    const argv = Array.isArray(terminal?.argv) ? terminal.argv : [];
    for (const arg of argv) {
      const found = matchProviderToken(arg);
      if (found) return found;
    }
    const byName = matchProviderToken(terminal?.name) ?? matchProviderToken(terminal?.template);
    if (byName) return byName;
  }
  return null;
}

function usageGlyph(t) {
  return h_flex().gap(1.5).h(11).w(11).flex_none().items_end()
    .children([4, 7, 10].map(height => div().w(2.5).h(height).rounded(1).bg(t.accent)));
}

const stop = (_e, cx) => cx.stop_propagation();

export default class CliPane extends View {
  init() {
    this.width = 640;
    this.t3Busy = false;
  }

  toggleT3Sync(p, terminal, name, cx) {
    if (this.t3Busy) return;
    const localAddr = localWslAddress(p.terminal);
    if (!localAddr) return;
    const isSynced = terminal?.labels?.["herdr.t3.synced"] === "1";
    if (isSynced) {
      this.closeTools();
      openOverlay({
        mod: "cli-t3-sync",
        kind: "popup",
        width: 228,
        height: 158,
        props: {
          mode: "pane-menu",
          terminal: p.terminal,
          title: name,
        },
      });
      return;
    }

    this.t3Busy = true;
    cx.notify();
    cx.spawn(async cx => {
      try {
        const args = ["attach", localAddr, "--json"];
        if (p.cwd) args.push("--cwd", p.cwd);
        const res = await exec("sh", ["-lc", T3_SYNC_WRAPPER, "sh", ...args], { on: "wsl", timeout: 35000 });
        const raw = (res.stdout ?? "").trim();
        let parsed = null;
        if (raw) {
          try { parsed = JSON.parse(raw); } catch { parsed = null; }
        }
        if (res.code !== 0 || (parsed && parsed.ok === false)) {
          const msg = parsed?.error || (res.stderr ?? "").trim() || raw || `退出码 ${res.code}`;
          throw new Error(msg);
        }
        notify({
          title: "已接入 T3 手机会话",
          body: `${name} (${localAddr}) 已同步到 T3 原生聊天`,
          level: "success",
        });
      } catch (err) {
        notify({
          title: "接入 T3 失败",
          body: String(err?.message || err),
          level: "error",
        });
      } finally {
        this.t3Busy = false;
        cx.notify();
      }
    });
  }

  t3SyncButton(t, p, terminal, name, compact) {
    const isSynced = terminal?.labels?.["herdr.t3.synced"] === "1";
    const label = this.t3Busy ? "同步中…" : isSynced ? (compact ? "T3 ✓" : "已接入 T3 ✓") : (compact ? "T3" : "接入 T3");
    const tip = isSynced
      ? "已接入 T3 手机原生聊天（点击管理或取消接入）"
      : "一键接入 T3，在手机 T3 原生聊天框直接操作回复";
    return Button.new(`ph-t3-${p.pane}`)
      .h(22)
      .px(compact ? 6 : 7)
      .rounded(6)
      .flex_none()
      .cursor_pointer()
      .border_1()
      .border_color("#00000000")
      .when(isSynced, el => el.bg(t.selected))
      .text_color(isSynced ? t.accent : t.muted)
      .hover(s => s.bg(t.hover).text_color(t.foreground))
      .focus(s => s.border_color(t.accent))
      .disabled(Boolean(this.t3Busy))
      .accessibility_label(label)
      .tooltip(tip)
      .on_mouse_down("left", stop)
      .on_click((_e, cx) => {
        cx.stop_propagation();
        this.toggleT3Sync(p, terminal, name, cx);
      })
      .child(h_flex().gap(4).items_center()
        .when(isSynced, row => row.child(div().size(5).rounded(3).flex_none().bg(t.accent)))
        .child(div().text_size(11.5).font_medium().child(label)));
  }

  closeTools() {
    const view = props();
    if (view?.mode === "tools" && view.overlay) closeOverlay(view.overlay);
  }

  me() {
    const target = props()?.pane;
    return panes().find(p => p.pane === target);
  }

  actionButton(t, id, label, glyph, command, args) {
    return Button.new(id)
      .size(22)
      .px(0)
      .rounded(6)
      .flex_none()
      .justify_center()
      .cursor_pointer()
      .border_1()
      .border_color("#00000000")
      .text_color(t.dim)
      .hover(s => s.bg(t.hover).text_color(t.foreground))
      .focus(s => s.border_color(t.accent).text_color(t.foreground))
      .accessibility_label(label)
      .tooltip(label)
      .on_mouse_down("left", stop)
      .on_click((_e, cx) => {
        cx.stop_propagation();
        this.closeTools();
        run(command, args);
      })
      .child(svg(`mods/pane/${glyph}.svg`).size(13));
  }

  usageButton(t, p, provider, name, compact) {
    const pane = p.pane;
    const terminal = p.terminal;
    return Button.new(`ph-usage-${pane}`)
      .h(22)
      .when(compact, el => el.w(24).px(0).justify_center())
      .when(!compact, el => el.px(7))
      .rounded(6)
      .flex_none()
      .cursor_pointer()
      .border_1()
      .border_color("#00000000")
      .text_color(t.muted)
      .hover(s => s.bg(t.hover).text_color(t.foreground))
      .focus(s => s.border_color(t.accent))
      .accessibility_label("会话用量")
      .tooltip("查看此窗格的会话用量")
      .on_mouse_down("left", stop)
      .on_click((_e, cx) => {
        cx.stop_propagation();
        this.closeTools();
        openOverlay({
          mod: "cli-usage",
          kind: "dialog",
          width: 560,
          height: 445,
          props: {
            mode: "session",
            pane,
            terminal,
            providerHint: provider,
            paneTitle: name,
            paneCwd: p.cwd ?? null,
          },
        });
      })
      .child(h_flex().gap(5).items_center()
        .child(usageGlyph(t))
        .when(!compact, row => row.child(div().text_size(11.5).font_medium().child("会话用量"))));
  }

  splitButtons(t, pane) {
    return [
      this.actionButton(t, "ph-r-" + pane, "向右拆分窗格", "split-right", "pane.split", { direction: "right", pane }),
      this.actionButton(t, "ph-d-" + pane, "向下拆分窗格", "split-down", "pane.split", { direction: "down", pane }),
    ];
  }

  renderTools(t, p, terminal, provider, name) {
    return v_flex().size_full().min_w(0).p(10).gap(7).bg(t.popover)
      .child(h_flex().min_w(0).items_center().gap(7)
        .when(Boolean(p.program?.icon), el => el.child(icon(p.program, 14, t.muted)))
        .child(div().min_w(0).truncate().text_size(13).font_semibold().text_color(t.foreground)
          .child(name)))
      .when(Boolean(p.cwd), el => el.child(div().min_w(0).truncate().text_size(11).text_color(t.dim)
        .child(folder(p.cwd))))
      .child(h_flex().min_w(0).items_center().gap(4)
        .when(Boolean(provider), el => el.child(this.usageButton(t, p, provider, name, false)))
        .when(Boolean(localWslAddress(p.terminal)), el => el.child(this.t3SyncButton(t, p, terminal, name, false)))
        .child(div().flex_1())
        .children(this.splitButtons(t, p.pane)));
  }

  render() {
    const t = theme();
    const p = this.me();
    if (!p) return div();
    const terminal = p.terminal ? terminals().find(item => item.address === p.terminal) : null;
    const provider = detectPaneProvider(p, terminal);
    const providerTitle = { codex: "Codex", claude: "Claude Code", antigravity: "Antigravity" }[provider];
    const name = p.name
      || ((p.program?.agent || p.program?.shell) && p.program.name)
      || providerTitle
      || p.title
      || p.program?.name
      || "shell";
    if (props()?.mode === "tools") return this.renderTools(t, p, terminal, provider, name);
    const pic = icon(p.program, 14, p.focused ? t.foreground : t.muted);
    const st = p.status;
    const pane = p.pane;
    const cwdText = folder(p.cwd);
    const bottom = paneFrame(layout())?.header?.position === "bottom";
    const width = this.width || 640;
    const compact = width < 420;
    const veryCompact = width < 300;
    const showSplit = width >= 210;
    const showProgramIcon = Boolean(pic) && width >= 170;

    return h_flex()
      .id(`pane-head-${pane}`)
      .size_full()
      .min_w(0)
      .px(compact ? 7 : 12)
      .gap(compact ? 5 : 8)
      .items_center()
      .bg(p.focused ? t.raised : t.surface)
      .when(bottom, el => el.border_t(1))
      .when(!bottom, el => el.border_b(1))
      .border_color(t.border)
      .text_size(12)
      .on_size_change((size, cx) => {
        const zoom = Number(settings()?.zoom) || 1;
        const next = Math.round(size.width / zoom);
        if (next > 0 && Math.abs(next - this.width) >= 6) {
          this.width = next;
          cx.notify();
        }
      })
      .on_click(() => run("pane.focus", { pane }))
      .when(showProgramIcon, el => el.child(pic))
      .child(h_flex().flex_1().min_w(0).gap(6).items_center()
        .child(div()
          .min_w(0)
          .max_w(veryCompact ? 96 : compact ? 140 : 220)
          .truncate()
          .text_size(13)
          .when(p.focused, el => el.font_semibold())
          .text_color(p.focused ? t.foreground : t.muted)
          .tooltip(name)
          .child(name))
        .when(!veryCompact && Boolean(cwdText), row => row.child(
          div().flex_1().min_w(0).truncate().text_size(12).text_color(t.dim).tooltip(p.cwd ?? cwdText).child(cwdText))))
      .when(st === "working", el => el.child(
        svg("mods/workspace-chrome/spinner.svg").size(12).flex_none().text_color(t.working).spin(900)))
      .when(st === "blocked", el => el.child(
        div().flex_none().px(veryCompact ? 5 : 6).h(18).flex().items_center().rounded(6)
          .bg(t.blocked + "26").text_size(10.5).font_semibold().text_color(t.blocked)
          .tooltip("等待输入")
          .child(veryCompact ? "!" : "待确认")))
      .when(st === "done", el => el.child(div().size(7).flex_none().rounded(4).bg(t.done).tooltip("已完成")))
      .when(Boolean(localWslAddress(p.terminal)), el => el.child(this.t3SyncButton(t, p, terminal, name, compact)))
      .when(Boolean(provider), el => el.child(this.usageButton(t, p, provider, name, compact)))
      .child(h_flex().gap(2).flex_none().items_center()
        .when(showSplit, row => row.children(this.splitButtons(t, pane)))
        .child(this.actionButton(t, `ph-z-${pane}`, p.zoomed ? "还原窗格大小" : "最大化此窗格", p.zoomed ? "unzoom" : "zoom", "pane.zoom", { pane }))
        .child(this.actionButton(t, `ph-x-${pane}`, "关闭窗格", "close", "pane.close", { pane })));
  }
}
