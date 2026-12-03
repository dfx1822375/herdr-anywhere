import { View, div, svg } from "gpui-kit";
import { Button, h_flex, v_flex } from "gpui-base";
import {
  checking,
  closeOverlay,
  exec,
  notify,
  openOverlay,
  props,
  run,
  terminals,
  theme,
} from "herdr";

const SYNC_WRAPPER = 'exec "$HOME/.local/bin/herdr-t3-sync" "$@"';

async function runSyncCli(args, timeout = 30000) {
  const res = await exec("sh", ["-lc", SYNC_WRAPPER, "sh", ...args], { on: "wsl", timeout });
  const raw = (res.stdout ?? "").trim();
  let parsed = null;
  if (raw) {
    try {
      parsed = JSON.parse(raw);
    } catch {
      const idx = raw.lastIndexOf("\n");
      if (idx >= 0) {
        try {
          parsed = JSON.parse(raw.slice(idx + 1));
        } catch {
          parsed = null;
        }
      }
    }
  }
  if (res.code !== 0 || (parsed && parsed.ok === false)) {
    const errText = parsed?.error || (res.stderr ?? "").trim() || raw || `命令退出码 ${res.code}`;
    throw new Error(errText);
  }
  return parsed ?? { ok: true };
}

function localAddress(address) {
  if (!address || typeof address !== "string") return "";
  return address.includes("/") ? address.split("/", 2)[1] : address;
}

function countLiveSynced() {
  let count = 0;
  for (const term of terminals()) {
    if (term?.state === "live" && term?.labels?.["herdr.t3.synced"] === "1") {
      count += 1;
    }
  }
  return count;
}

function statusColor(t, statusKey) {
  if (statusKey === "working") return t.working;
  if (statusKey === "blocked") return t.blocked;
  if (statusKey === "done") return t.done;
  if (statusKey === "idle") return t.idle ?? t.dim;
  return t.dim;
}

const stop = (_e, cx) => cx.stop_propagation();

export default class CliT3Sync extends View {
  init(_props, cx) {
    this.loading = false;
    this.saving = false;
    this.error = "";
    this.sessions = [];
    this.checked = {};
    this.initialChecked = {};
    this.archiveOnDetach = false;

    const p = props() ?? {};
    if (!checking() && (p.overlay || p.mode === "dialog") && p.mode !== "pane-menu") {
      this.loadSessions(cx);
    }
  }

  loadSessions(cx) {
    if (this.loading) return;
    this.loading = true;
    this.error = "";
    cx.notify();
    cx.spawn(async cx => {
      try {
        const data = await runSyncCli(["list", "--json"], 20000);
        const list = Array.isArray(data?.sessions) ? data.sessions : [];
        const checked = {};
        for (const item of list) {
          checked[item.address] = Boolean(item.synced);
        }
        this.sessions = list;
        this.checked = { ...checked };
        this.initialChecked = { ...checked };
        this.error = "";
      } catch (err) {
        this.error = String(err?.message || err || "读取 Herdr 会话列表失败");
      } finally {
        this.loading = false;
        cx.notify();
      }
    });
  }

  applyBatch(overlay, cx) {
    if (this.saving || this.loading) return;
    const toAttach = [];
    const toDetach = [];
    for (const item of this.sessions) {
      const prev = Boolean(this.initialChecked[item.address]);
      const next = Boolean(this.checked[item.address]);
      if (!prev && next) toAttach.push(item.address);
      else if (prev && !next) toDetach.push(item.address);
    }
    if (toAttach.length === 0 && toDetach.length === 0) {
      if (overlay) closeOverlay(overlay);
      return;
    }

    this.saving = true;
    this.error = "";
    cx.notify();
    cx.spawn(async cx => {
      try {
        const args = ["batch", "--json"];
        if (toAttach.length > 0) args.push("--attach", toAttach.join(","));
        if (toDetach.length > 0) args.push("--detach", toDetach.join(","));
        if (this.archiveOnDetach) args.push("--archive");

        const res = await runSyncCli(args, 60000);
        const attCount = res?.attached?.length ?? 0;
        const detCount = res?.detached?.length ?? 0;
        notify({
          title: "T3 会话同步完成",
          body: `新接入 ${attCount} 个，取消 ${detCount} 个，可在手机 T3 原生聊天直接回复`,
          level: "success",
        });
        if (overlay) closeOverlay(overlay);
      } catch (err) {
        this.error = String(err?.message || err || "同步失败");
        notify({
          title: "T3 同步失败",
          body: this.error,
          level: "error",
        });
      } finally {
        this.saving = false;
        cx.notify();
      }
    });
  }

  runPaneDetach(address, archive, overlay, cx) {
    if (this.saving) return;
    this.saving = true;
    cx.notify();
    cx.spawn(async cx => {
      try {
        const args = ["detach", localAddress(address), "--json"];
        if (archive) args.push("--archive");
        await runSyncCli(args, 25000);
        notify({
          title: archive ? "已取消接入并归档 T3 线程" : "已取消 T3 接入",
          body: `终端 ${localAddress(address)} 已解除同步`,
          level: "info",
        });
        if (overlay) closeOverlay(overlay);
      } catch (err) {
        notify({
          title: "取消接入失败",
          body: String(err?.message || err),
          level: "error",
        });
      } finally {
        this.saving = false;
        cx.notify();
      }
    });
  }

  renderStatusButton() {
    const t = theme();
    const count = countLiveSynced();
    const label = count > 0 ? `T3 同步 (${count})` : "T3 同步";
    const dotColor = count > 0 ? t.accent : t.dim;
    const tip = count > 0
      ? `已有 ${count} 个会话接入 T3 手机原生聊天（点击管理勾选）`
      : "勾选 Herdr 会话接入 T3 手机原生聊天";

    return h_flex().id("t3-sync-status-bar").size_full().pl(2).pr(4).gap(6).items_center().justify_end()
      .bg(t.chrome).border_t(1).border_color(t.border).text_size(11.8).text_color(t.muted)
      .child(div().w(1).h(12).flex_none().bg(t.border))
      .child(Button.new("t3-sync-open")
        .h(22).px(7).rounded(5).flex_none().cursor_pointer()
        .border_1().border_color("#00000000")
        .bg(t.chrome).text_color(count > 0 ? t.foreground : t.muted)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .focus(s => s.border_color(t.accent).text_color(t.foreground))
        .accessibility_label("T3 同步")
        .tooltip(tip)
        .on_mouse_down("left", stop)
        .on_click(() => {
          openOverlay({
            mod: "cli-t3-sync",
            kind: "dialog",
            width: 560,
            height: 460,
            props: { mode: "dialog" },
          });
        })
        .child(h_flex().gap(5).items_center().whitespace_nowrap()
          .child(div().size(6).rounded(3).flex_none().bg(dotColor))
          .child(label)));
  }

  renderPaneMenu(p) {
    const t = theme();
    const overlay = p.overlay;
    const addr = p.terminal || "";
    const title = p.title || localAddress(addr);

    const menuBtn = (id, label, danger, onClick) =>
      Button.new(id)
        .w_full().h(30).px(10).rounded(6).justify_start().cursor_pointer()
        .border_1().border_color("#00000000")
        .text_color(danger ? t.blocked : t.foreground)
        .hover(s => s.bg(t.hover))
        .disabled(Boolean(this.saving))
        .on_mouse_down("left", stop)
        .on_click(onClick)
        .child(div().truncate().text_size(12.5).child(label));

    return v_flex().id("t3-pane-menu").size_full().p(6).gap(3).bg(t.popover).text_color(t.foreground)
      .child(div().px(8).py(4).text_size(11.5).text_color(t.dim).truncate().child(`已接入 T3 · ${title}`))
      .child(div().h(1).w_full().bg(t.border))
      .child(menuBtn("t3-detach-keep", this.saving ? "处理中…" : "取消接入（保留 T3 记录）", false, (_e, cx) => {
        this.runPaneDetach(addr, false, overlay, cx);
      }))
      .child(menuBtn("t3-detach-archive", "取消接入并归档 T3 线程", true, (_e, cx) => {
        this.runPaneDetach(addr, true, overlay, cx);
      }))
      .child(div().h(1).w_full().bg(t.border))
      .child(menuBtn("t3-open-batch", "批量勾选管理所有会话…", false, () => {
        if (overlay) closeOverlay(overlay);
        openOverlay({
          mod: "cli-t3-sync",
          kind: "dialog",
          width: 560,
          height: 460,
          props: { mode: "dialog" },
        });
      }));
  }

  renderDialog(overlay) {
    const t = theme();
    const total = this.sessions.length;
    const selectedCount = this.sessions.filter(item => this.checked[item.address]).length;

    let changedCount = 0;
    for (const item of this.sessions) {
      if (Boolean(this.checked[item.address]) !== Boolean(this.initialChecked[item.address])) {
        changedCount += 1;
      }
    }

    const header = h_flex().w_full().px(14).py(10).gap(8).items_center().justify_between().flex_none()
      .border_b(1).border_color(t.border)
      .child(h_flex().gap(8).items_center().min_w(0)
        .child(div().text_size(13.5).font_semibold().text_color(t.foreground).child("勾选接入 T3 手机会话"))
        .child(div().text_size(11.5).text_color(t.dim).child(`已选 ${selectedCount}/${total}`)))
      .child(h_flex().gap(6).items_center().flex_none()
        .child(Button.new("t3-refresh")
          .h(26).px(8).rounded(6).cursor_pointer()
          .border_1().border_color(t.border).bg(t.surface).text_color(t.muted)
          .hover(s => s.bg(t.hover).text_color(t.foreground))
          .disabled(Boolean(this.loading || this.saving))
          .on_mouse_down("left", stop)
          .on_click((_e, clickCx) => this.loadSessions(clickCx))
          .child(div().text_size(11.8).child(this.loading ? "加载中…" : "刷新")))
        .child(Button.new("t3-close")
          .size(26).px(0).flex_none().justify_center().rounded(6).cursor_pointer()
          .border_1().border_color("#00000000").text_color(t.muted)
          .hover(s => s.bg(t.hover).text_color(t.foreground))
          .on_mouse_down("left", stop)
          .on_click(() => { if (overlay) closeOverlay(overlay); })
          .child(svg("mods/pane/close.svg").size(12))));

    const toolbar = h_flex().w_full().px(14).py(7).gap(8).items_center().justify_between().flex_none()
      .border_b(1).border_color(t.border).bg(t.surface)
      .child(div().text_size(11.5).text_color(t.muted).child("勾选后将在手机 T3 原生聊天侧栏出现，关闭后发消息可自动拉起续聊"))
      .child(h_flex().gap(6).flex_none()
        .child(Button.new("t3-select-all")
          .h(22).px(7).rounded(5).cursor_pointer()
          .border_1().border_color(t.border).bg(t.background).text_color(t.foreground)
          .hover(s => s.bg(t.hover))
          .disabled(Boolean(this.loading || this.saving || total === 0))
          .on_mouse_down("left", stop)
          .on_click((_e, clickCx) => {
            const next = {};
            for (const item of this.sessions) next[item.address] = true;
            this.checked = next;
            clickCx.notify();
          })
          .child(div().text_size(11).child("全选")))
        .child(Button.new("t3-select-none")
          .h(22).px(7).rounded(5).cursor_pointer()
          .border_1().border_color(t.border).bg(t.background).text_color(t.muted)
          .hover(s => s.bg(t.hover).text_color(t.foreground))
          .disabled(Boolean(this.loading || this.saving || total === 0))
          .on_mouse_down("left", stop)
          .on_click((_e, clickCx) => {
            const next = {};
            for (const item of this.sessions) next[item.address] = false;
            this.checked = next;
            clickCx.notify();
          })
          .child(div().text_size(11).child("清空"))));

    let body;
    if (this.loading && this.sessions.length === 0) {
      body = v_flex().id("t3-sync-loading").flex_1().min_h(0).w_full().items_center().justify_center()
        .child(div().text_size(12.5).text_color(t.muted).child("正在读取 Herdr 存活会话…"));
    } else if (this.sessions.length === 0) {
      body = v_flex().id("t3-sync-empty").flex_1().min_h(0).w_full().p(20).gap(6).items_center().justify_center()
        .child(div().text_size(13).text_color(t.muted).child("当前没有可接入的 WSL Herdr 会话"))
        .child(div().text_size(11.8).text_color(t.dim).child("在任意项目中打开 Agent 会话后，可在此一键勾选接入 T3"));
    } else {
      body = v_flex().id("t3-sync-list").flex_1().min_h(0).w_full().p(10).gap(6).overflow_y_scrollbar()
        .children(this.sessions.map((item, idx) => {
          const isOn = Boolean(this.checked[item.address]);
          const wasOn = Boolean(this.initialChecked[item.address]);
          const modified = isOn !== wasOn;
          const projPrefix = item.group_path ? `${item.group_path} / ${item.project_name}` : item.project_name;
          const stColor = statusColor(t, item.status_key);

          return h_flex().id(`t3-row-${idx}`).w_full().min_w(0).px(10).py(8).gap(9).rounded(7)
            .items_center().flex_none().cursor_pointer()
            .border_1().border_color(isOn ? t.accent : t.border)
            .bg(isOn ? t.selected : t.surface)
            .hover(s => s.bg(t.hover))
            .on_mouse_down("left", stop)
            .on_click((_e, clickCx) => {
              if (this.saving) return;
              this.checked = { ...this.checked, [item.address]: !isOn };
              clickCx.notify();
            })
            .child(div().size(16).rounded(4).flex_none().flex().items_center().justify_center()
              .border_1().border_color(isOn ? t.accent : t.input)
              .bg(isOn ? t.accent : t.background)
              .text_size(11).font_bold().text_color(t.solid_foreground ?? "#ffffff")
              .child(isOn ? "✓" : ""))
            .child(v_flex().flex_1().min_w(0).gap(2)
              .child(h_flex().gap(6).items_center().min_w(0)
                .child(div().truncate().text_size(12.5).font_medium().text_color(t.foreground).child(item.title || item.address))
                .when(modified, el => el.child(div().px(5).py(1).rounded(4).flex_none().text_size(10)
                  .bg(t.raised).text_color(t.accent).child(isOn ? "待接入" : "待取消"))))
              .child(h_flex().gap(6).items_center().min_w(0)
                .child(div().truncate().text_size(11.2).text_color(t.dim).child(`${projPrefix} · ${item.address}`))))
            .child(div().px(6).py(2).rounded(4).flex_none().text_size(11).bg(t.raised).text_color(t.muted)
              .child(item.provider_label || item.provider))
            .child(h_flex().gap(4).items_center().flex_none()
              .child(div().size(6).rounded(3).flex_none().bg(stColor))
              .child(div().text_size(11).text_color(t.muted).child(item.status_label || "未知")));
        }));
    }

    const footer = h_flex().w_full().px(14).py(10).gap(8).items_center().justify_between().flex_none()
      .border_t(1).border_color(t.border)
      .child(Button.new("t3-archive-toggle")
        .h(26).px(6).rounded(5).cursor_pointer()
        .border_1().border_color("#00000000").text_color(t.muted)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .on_mouse_down("left", stop)
        .on_click((_e, clickCx) => {
          this.archiveOnDetach = !this.archiveOnDetach;
          clickCx.notify();
        })
        .child(h_flex().gap(6).items_center()
          .child(div().size(13).rounded(3).flex().items_center().justify_center()
            .border_1().border_color(this.archiveOnDetach ? t.accent : t.input)
            .bg(this.archiveOnDetach ? t.accent : t.background)
            .text_size(9.5).text_color(t.solid_foreground ?? "#ffffff")
            .child(this.archiveOnDetach ? "✓" : ""))
          .child(div().text_size(11.5).child("取消勾选时同时归档 T3 线程"))))
      .child(h_flex().gap(8).flex_none()
        .child(Button.new("t3-cancel")
          .h(28).px(12).rounded(6).cursor_pointer()
          .border_1().border_color(t.border).bg(t.surface).text_color(t.foreground)
          .hover(s => s.bg(t.hover))
          .disabled(Boolean(this.saving))
          .on_mouse_down("left", stop)
          .on_click(() => { if (overlay) closeOverlay(overlay); })
          .child("关闭"))
        .child(Button.new("t3-apply")
          .h(28).px(14).rounded(6).cursor_pointer()
          .bg(t.solid).text_color(t.solid_foreground)
          .disabled(Boolean(this.saving || this.loading || changedCount === 0))
          .on_mouse_down("left", stop)
          .on_click((_e, clickCx) => this.applyBatch(overlay, clickCx))
          .child(this.saving ? "同步中…" : changedCount > 0 ? `同步变更 (${changedCount})` : "无变更")));

    return v_flex().id("t3-sync-dialog").size_full().min_h(0).bg(t.popover).text_color(t.foreground)
      .child(header)
      .child(toolbar)
      .when(Boolean(this.error), el => el.child(
        div().w_full().px(14).py(6).bg(t.blocked + "22").text_size(11.5).text_color(t.blocked).child(this.error)))
      .child(body)
      .child(footer);
  }

  render() {
    const p = props() ?? {};
    if (p.mode === "pane-menu") {
      return this.renderPaneMenu(p);
    }
    if (p.overlay || p.mode === "dialog") {
      return this.renderDialog(p.overlay);
    }
    return this.renderStatusButton();
  }
}
