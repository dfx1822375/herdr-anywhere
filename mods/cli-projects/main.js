import { View, div, svg, image } from "gpui-kit";
import { Button, Input, InputState, ScrollHandle, h_flex, v_flex } from "gpui-base";
import { closeOverlay, exec, knownAgents, layout, machines, notify, openOverlay, pickFolder, props, run, setShared, shared, spaces, theme } from "herdr";
import { initial } from "./catalog.js";

const T3_SYNC_WRAPPER = 'exec "$HOME/.local/bin/herdr-t3-sync" "$@"';

function syncProjectToT3(project, syncAll = false) {
  if (!project?.folder || project.machine !== "wsl") return;
  const args = ["attach-project", project.folder, "--project-name", project.name || "Herdr", "--json"];
  if (syncAll) args.push("--all");
  notify({
    title: syncAll ? `正在同步「${project.name}」全部会话到 T3…` : `正在将「${project.name}」接入 T3…`,
    level: "info",
    timeout: 2500,
  });
  exec("sh", ["-lc", T3_SYNC_WRAPPER, "sh", ...args], { on: "wsl", timeout: 45000 })
    .then(res => {
      const raw = (res.stdout ?? "").trim();
      let parsed = null;
      if (raw) {
        try { parsed = JSON.parse(raw); } catch { parsed = null; }
      }
      if (res.code !== 0 || (parsed && parsed.ok === false)) {
        throw new Error(parsed?.error || (res.stderr ?? "").trim() || raw || `退出码 ${res.code}`);
      }
      if (syncAll) {
        notify({
          title: `已同步「${project.name}」到 T3`,
          body: `共同步 ${parsed?.count ?? 0} 个在线会话`,
          level: "success",
        });
      } else {
        notify({
          title: `已将「${project.name}」接入 T3`,
          body: "手机端进入该线程后可用 /sessions 和 /resume 随时切换或拉起同目录任意会话",
          level: "success",
        });
      }
    })
    .catch(err => {
      notify({
        title: `接入 T3 失败 (${project.name})`,
        body: String(err?.message || err),
        level: "error",
      });
    });
}

const STATE = "cli-projects.catalog";
const PINNED = "@pinned";
const mod = "cli-projects";
const icon = (name, color) => svg(`mods/workspace-chrome/${name}.svg`).size(14).flex_none().text_color(color);
const model = () => shared(STATE) ?? initial;
const store = patch => setShared(STATE, { ...model(), ...patch });
const toggle = (list, id) => list.includes(id) ? list.filter(item => item !== id) : [...list, id];

function findNode(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = findNode(child, id);
    if (found) return found;
  }
  return null;
}

const isNarrowSidebar = () => (findNode(layout(), "sidebar")?.size?.px ?? Infinity) < 160;

function directoryKey(machine, folder) {
  let path = folder.replace(/[\\/]+$/, "");
  if (!machine) path = path.replace(/\\/g, "/").toLowerCase();
  return JSON.stringify([machine || "", path]);
}

function projectsWithSpaces(state, live) {
  const unmatched = [...live];
  const projects = state.projects.map(project => {
    const index = unmatched.findIndex(space =>
      directoryKey(space.machine, space.folder) === directoryKey(project.machine, project.folder));
    const space = index < 0 ? null : unmatched.splice(index, 1)[0];
    return { ...project, space };
  });
  const hidden = new Set(state.hiddenDirectories ?? []);
  return projects.concat(unmatched
    .filter(space => !hidden.has(directoryKey(space.machine, space.folder)))
    .map(space => ({
      id: space.id, name: space.name, folder: space.folder, machine: space.machine ?? "", group: null, tool: null, space
    })));
}

function setProject(project, patch, before, clearGroup = false) {
  const state = model();
  const { space, ...entry } = { ...project, ...patch };
  const updated = state.projects.filter(item => item.id !== entry.id);
  const index = before ? updated.findIndex(item => item.id === before) : clearGroup ? -1 : state.projects.findIndex(item => item.id === entry.id);
  updated.splice(index < 0 ? updated.length : index, 0, entry);
  store({ projects: updated, ...(clearGroup ? { collapsed: state.collapsed.filter(id => id !== entry.group) } : {}) });
}

function removeProject(project) {
  const state = model();
  const key = directoryKey(project.machine, project.folder);
  store({
    projects: state.projects.filter(item => item.id !== project.id),
    pinned: state.pinned.filter(id => id !== project.id),
    hiddenDirectories: [...new Set([...(state.hiddenDirectories ?? []), key])],
  });
}

function removeGroup(group) {
  const state = model();
  const parent = group.parent ?? null;
  store({
    groups: state.groups.filter(item => item.id !== group.id)
      .map(item => item.parent === group.id ? { ...item, parent } : item),
    projects: state.projects.map(item => item.group === group.id ? { ...item, group: parent } : item),
    collapsed: state.collapsed.filter(id => id !== group.id),
  });
}

function popup(mode, data = {}, dialog = false) {
  const heights = { "project-form": 345, "group-form": 268, "agent-form": 248, "project-menu": 392, "icon-menu": 392 };
  openOverlay({
    mod, kind: dialog ? "dialog" : "popup", width: dialog ? 440 : 254,
    height: heights[mode] ?? (dialog ? 344 : 350), props: { mode, ...data }
  });
}

function groupTool(state, id) {
  const groups = new Map(state.groups.map(group => [group.id, group]));
  const seen = new Set();
  while (id && !seen.has(id)) {
    seen.add(id);
    const group = groups.get(id);
    if (!group || group.tool !== undefined) return group?.tool ?? null;
    id = group.parent;
  }
  return null;
}

function agentName(key) {
  return { codex: "Codex", claude: "Claude Code", antigravity: "Antigravity" }[key] ?? key;
}

function launchLabel(project) {
  return project.tool ? "启动 " + agentName(project.tool) : "新建终端";
}

async function launch(project, terminal = false) {
  try {
    const machine = project.space?.machine ?? project.machine ?? "";
    let agent;
    if (!terminal && project.tool) {
      agent = (await knownAgents({ on: machine || null }))
        .find(item => item.key === project.tool && item.installed);
      if (!agent?.run?.length) {
        notify({ title: agentName(project.tool) + " 当前不可用", body: "请在项目菜单里更换快速启动 Agent，或新建普通终端。", level: "warning" });
        return;
      }
    }
    const args = { folder: project.folder || undefined, ...(agent ? { argv: agent.run } : {}) };
    if (project.space) {
      run("tab.new", { ...args, space: project.space.id, ...(agent ? { name: agent.name } : {}) });
    } else {
      run("space.new", { ...args, machine, name: project.name, ...(agent ? { tab: agent.name } : {}) });
    }
  } catch {
    notify({ title: "无法读取全局 Agent 启动配置", level: "error" });
  }
}

function button(id, label, child, action) {
  const t = theme();
  return Button.new(id)
    .rounded(6)
    .border_1()
    .border_color("#00000000")
    .cursor_pointer()
    .hover(s => s.bg(t.hover))
    .focus(s => s.border_color(t.accent))
    .accessibility_label(label)
    .on_click(action)
    .child(child);
}

const actionIcon = (id, name, label, color, action, active = false) => {
  const t = theme();
  return button(id, label, icon(name, active ? t.accent : color), action)
    .w(27).h(27).px(0).flex_none().justify_center()
    .when(active, el => el.bg(t.selected).border_color(t.accent))
    .tooltip(label);
};

const AVATAR_COLORS = ["#2c6762", "#835234", "#3f6099", "#69508b", "#426c4c", "#85455f"];
const LEADING_EMOJI = /^(?:[#*0-9]\uFE0F?\u20E3|\p{Regional_Indicator}{2}|\p{Extended_Pictographic}\uFE0F?[\p{Emoji_Modifier}\u{E0020}-\u{E007F}]*(?:\u200D\p{Extended_Pictographic}\uFE0F?\p{Emoji_Modifier}?)*)/u;
const PROJECT_ICONS = new Map([
  ["code", ["代码", "icons/command-code.svg", "#41608e"]],
  ["python", ["Python", "icons/python.svg", "#316485"]],
  ["java", ["Java", "icons/java.svg", "#87503a"]],
  ["git", ["Git 仓库", "icons/git.svg", "#8b493a"]],
  ["codex", ["Codex", "icons/codex.svg", "#3e4a78", true]],
  ["claude", ["Claude", "icons/claude.svg", "#84533e", true]],
  ["antigravity", ["Antigravity", "icons/antigravity.svg", "#374869", true]],
  ["terminal", ["终端", "mods/workspace-chrome/terminal.svg", "#396759"]],
  ["folder", ["目录", "mods/workspace-chrome/folder.svg", "#686040"]],
  ["server", ["服务器", "mods/workspace-chrome/server.svg", "#4d5e7b"]],
  ["layers", ["分组", "mods/workspace-chrome/layers.svg", "#69508b"]],
]);

function defaultProjectIcon(project) {
  const words = (project.name + " " + (project.folder ?? "")).toLowerCase().match(/[a-z0-9]+/g) ?? [];
  const agent = ["codex", "claude", "antigravity"].find(name => words.includes(name));
  if (agent || words.includes("agy")) return agent ?? "antigravity";
  if (words.includes("python") && !words.includes("java")) return "python";
  if (words.includes("java") && !words.includes("python") && !words.includes("py")) return "java";
  return project.space?.branch ? "git" : null;
}

function avatarColor(name) {
  let hash = 0;
  for (const char of name) hash = (Math.imul(31, hash) + char.codePointAt(0)) >>> 0;
  return AVATAR_COLORS[hash % AVATAR_COLORS.length];
}

function avatarTile(name, choice, size = 22, color) {
  const preset = PROJECT_ICONS.get(choice);
  const emoji = LEADING_EMOJI.exec(name)?.[0];
  const fill = color ?? preset?.[2] ?? avatarColor(name);
  const face = preset?.[3]
    ? image(preset[1]).w(15).h(15)
    : preset
      ? svg(preset[1]).size(14).text_color("#ffffff")
      : div().text_size(emoji ? 14 : 11).text_color("#ffffff").font_semibold()
          .child(emoji ?? ([...name][0]?.toUpperCase() || "?"));
  return h_flex().size(size).rounded(5).flex_none().items_center().justify_center().bg(fill).child(face);
}

function projectTile(project) {
  const custom = PROJECT_ICONS.has(project.icon) ? project.icon : null;
  const choice = custom ?? (LEADING_EMOJI.test(project.name) ? null : defaultProjectIcon(project));
  return avatarTile(project.name, choice, 22, custom ? undefined : avatarColor(project.name));
}

function displayName(name) {
  const emoji = LEADING_EMOJI.exec(name)?.[0];
  return emoji ? name.slice(emoji.length).trimStart() || name : name;
}

function treeGuide(t) {
  return div().absolute().left(-7).top(0).bottom(0).w(1).bg(t.border);
}

function statusGlyph(status, t) {
  if (!status) return null;
  if (status === "working") return svg("mods/workspace-chrome/spinner.svg").size(12).flex_none().text_color(t.working).spin(900);
  if (status === "blocked") return div().size(14).rounded(4).flex_none().flex().items_center().justify_center()
    .bg(t.blocked + "26").text_size(10.5).font_bold().text_color(t.blocked).child("!");
  if (status === "done") return div().size(7).rounded(4).flex_none().bg(t.done);
  if (status === "idle") return div().size(7).rounded(4).flex_none().border(1.5).border_color(t.idle ?? t.dim);
  return null;
}

export default class ProjectSidebar extends View {
  init(_props, cx) {
    const p = props() ?? {};
    this.scroll = ScrollHandle.new();
    this.focusedField = null;
    if (!p.mode) return;
    if (p.mode.endsWith("-form")) {
      const state = model();
      const group = state.groups.find(item => item.id === p.id);
      const project = p.mode === "agent-form" ? projectsWithSpaces(state, spaces()).find(item => item.id === p.id) : null;
      this.machine = project?.machine ?? p.machine ?? spaces().find(space => space.active)?.machine
        ?? machines().find(machine => machine.name === "wsl")?.name ?? "";
      this.tool = p.mode === "agent-form" ? project?.tool ?? null : groupTool(state, p.id ?? p.group ?? p.parent);
      this.agents = [];
      this.agentRequest = 0;
      this.loadAgents(cx);
      if (p.mode === "agent-form") {
        this.agentProject = project;
        return;
      }
      this.name = InputState.new({ value: group?.name ?? p.name ?? "", placeholder: p.mode === "group-form" ? "分组名称" : "项目名称" });
      this.name.on("submit", (_e, cx) => this.submit(cx));
      this.name.on("focus", (_e, cx) => { this.focusedField = "name"; cx.notify(); });
      this.name.on("blur", (_e, cx) => { if (this.focusedField === "name") this.focusedField = null; cx.notify(); });
      if (p.mode === "project-form") {
        this.folder = InputState.new({ value: p.folder ?? "", placeholder: "/home/… 或 C:\\…" });
        this.folder.on("submit", (_e, cx) => this.submit(cx));
        this.folder.on("focus", (_e, cx) => { this.focusedField = "folder"; cx.notify(); });
        this.folder.on("blur", (_e, cx) => { if (this.focusedField === "folder") this.focusedField = null; cx.notify(); });
      }
      this.name.focus();
      cx.timer.after(300, () => this.name.focus());
    } else {
      this.menuFocus = cx.focus_handle();
      this.menuFocus.focus();
      this.menuIndex = 0;
    }
  }

  loadAgents(cx) {
    const request = ++this.agentRequest;
    const machine = this.machine;
    this.agents = [];
    this.agentHint = "正在读取全局 Agent…";
    cx.spawn(async loadCx => {
      try {
        const agents = await knownAgents({ on: machine || null });
        if (request !== this.agentRequest) return;
        this.agents = agents.filter(agent => agent.installed);
        this.agentHint = this.agents.length ? "" : "此环境没有已安装的 Agent";
      } catch {
        if (request !== this.agentRequest) return;
        this.agentHint = "无法读取此环境的 Agent";
      }
      loadCx.notify();
    });
  }

  agentChoices(p, t) {
    const choices = [{ key: null, name: "普通终端" }, ...this.agents];
    if (this.tool && !choices.some(agent => agent.key === this.tool)) {
      choices.push({ key: this.tool, name: agentName(this.tool) });
    }
    return v_flex().w_full().gap(5).flex_none()
      .child(div().text_size(12).text_color(t.muted).child(p.mode === "group-form" ? "分组默认 Agent" : "快速启动 Agent"))
      .child(h_flex().id("project-agent-options").w_full().min_w(0).h(32).items_center().gap(6).overflow_x_scrollbar()
        .children(choices.map(agent => {
          const selected = agent.key === this.tool;
          return button("project-agent-" + (agent.key ?? "shell"), agent.name, agent.name, (_e, cx) => {
            this.tool = agent.key;
            cx.notify();
          }).h(27).px(8).flex_none().whitespace_nowrap().selected(selected)
            .text_color(selected ? t.foreground : t.muted)
            .bg(selected ? t.selected : t.surface).border_color(selected ? t.accent : t.border);
        })))
      .when(Boolean(this.agentHint), el => el.child(div().text_size(11).text_color(t.dim).child(this.agentHint)));
  }

  browseFolder(cx) {
    if (this.browsing) return;
    const machine = this.machine;
    const selection = pickFolder({ prompt: "选择文件夹" });
    this.browsing = true;
    this.error = "";
    cx.notify();
    cx.spawn(async cx => {
      try {
        const picked = await selection;
        if (!picked) return;
        let folder = picked;
        if (machine === "wsl") {
          const result = await exec("wslpath", ["-u", picked], { on: machine, timeout: 5000 });
          folder = result.stdout.replace(/\r?\n$/, "");
          if (result.code !== 0 || !folder.startsWith("/")) {
            this.error = "所选文件夹无法在当前 WSL 中使用";
            return;
          }
        }
        this.folder.set_value(folder);
        if (!this.name.value().trim()) {
          const name = folder.replace(/[\\/]+$/, "").split(machine ? "/" : /[\\/]/).pop();
          if (name) this.name.set_value(name);
        }
      } catch {
        this.error = "无法读取所选文件夹，请重试";
      } finally {
        this.browsing = false;
        cx.notify();
      }
    });
  }

  submit(cx) {
    if (this.browsing) return;
    const p = props();
    const state = model();
    if (p.mode === "agent-form") {
      const project = projectsWithSpaces(state, spaces()).find(item => item.id === p.id);
      if (project) setProject(project, { tool: this.tool });
      closeOverlay(p.overlay);
      return;
    }
    const name = this.name.value().trim();
    let error;
    if (!name) error = "请输入名称";
    else if (p.mode === "group-form") {
      const group = state.groups.find(item => item.id === p.id);
      const parent = group?.parent ?? p.parent ?? null;
      if (state.groups.some(item => item.id !== p.id && item.parent === parent && item.name === name)) error = "同级已有这个分组";
      else if (group) store({ groups: state.groups.map(item => item.id === group.id ? { ...item, name, tool: this.tool } : item) });
      else store({
        groups: [...state.groups, { id: `group-${Date.now()}`, name, parent, tool: this.tool }],
        collapsed: state.collapsed.filter(id => id !== parent)
      });
    } else {
      const folder = this.folder.value().trim();
      const key = directoryKey(this.machine, folder);
      const absolute = this.machine ? folder.startsWith("/") : /^(?:[a-z]:[\\/]|\\\\)/i.test(folder);
      if (!absolute) error = this.machine ? "请输入 Linux 绝对路径" : "请输入 Windows 绝对路径";
      else if (projectsWithSpaces(state, spaces()).some(project =>
        directoryKey(project.machine, project.folder) === key)) error = "这个目录已在项目列表中";
      else {
        const group = p.group ?? null;
        store({
          projects: [...state.projects, { id: `project-${Date.now()}`, name, folder, machine: this.machine, group, tool: this.tool }],
          collapsed: state.collapsed.filter(id => id !== group),
          hiddenDirectories: (state.hiddenDirectories ?? []).filter(item => item !== key),
        });
      }
    }
    if (!error) closeOverlay(p.overlay);
    else { this.error = error; cx.notify(); }
  }

  form(p, t) {
    const field = (state, key) => Input.new(state)
      .h(34).px(9).rounded(6).border_1()
      .border_color(this.focusedField === key ? t.accent : t.input)
      .bg(t.background).text_color(t.foreground);
    return v_flex().w_full().p(16).gap(11).bg(t.popover).text_color(t.foreground).text_size(13)
      .on_key_down(e => { if (e.key === "escape") closeOverlay(p.overlay); })
      .child(div().text_size(15).font_semibold().child(p.title))
      .when(Boolean(this.name), el => el.child(field(this.name, "name").accessibility_label("名称")))
      .when(Boolean(this.agentProject), el => el.child(div().text_color(t.muted).truncate().child(this.agentProject.name)))
      .when(Boolean(this.folder), el => el
        .child(h_flex().items_center().gap(7)
          .child(field(this.folder, "folder").flex_1().min_w(0).accessibility_label("项目目录"))
          .when(!this.machine || this.machine === "wsl", row => row.child(
            button("browse", "浏览文件夹", "浏览…", (_e, cx) => this.browseFolder(cx))
              .h(34).px(11).flex_none().border_color(t.input).bg(t.surface).disabled(Boolean(this.browsing)))))
        .child(h_flex().gap(6).items_center().child(div().text_color(t.muted).child("运行环境"))
          .children(machines().map(machine => {
            const value = machine.name ?? "";
            const on = value === this.machine;
            return button(`machine-${value}`, value || "本机", value || "本机", (_e, cx) => {
              if (this.machine !== value) {
                this.machine = value;
                this.loadAgents(cx);
                cx.notify();
              }
            }).h(28).px(10).disabled(Boolean(this.browsing)).selected(on)
              .border_color(on ? t.accent : t.border)
              .bg(on ? t.selected : t.surface)
              .text_color(on ? t.foreground : t.muted);
          }))))
      .child(this.agentChoices(p, t))
      .when(Boolean(this.error), el => el.child(div().text_size(12).text_color(t.blocked).child(this.error)))
      .child(h_flex().justify_end().gap(8)
        .child(button("cancel", "取消", "取消", () => closeOverlay(p.overlay))
          .h(30).px(12).border_color(t.border).bg(t.surface))
        .child(button("save", "保存", "保存", (_e, cx) => this.submit(cx))
          .h(30).px(14).bg(t.solid).text_color(t.solid_foreground).hover(s => s.bg(t.solid)).disabled(Boolean(this.browsing))));
  }

  menu(p, t) {
    const state = model();
    const project = projectsWithSpaces(state, spaces()).find(item => item.id === p.id);
    const group = state.groups.find(item => item.id === p.id);
    const activeFilter = shared("cli-projects.filter") ?? "all";
    let items = [];
    if (p.mode === "project-menu" && project) {
      items = [
        [launchLabel(project), () => launch(project)],
        ["快速启动 Agent…", () => popup("agent-form", { title: "快速启动 Agent", id: p.id }, true)],
        ...(project.tool ? [["新建普通终端", () => launch(project, true)]] : []),
        ...(project.machine === "wsl" && project.folder ? [
          ["接入 T3（手机可用 /resume 切会话）", () => syncProjectToT3(project, false)],
          ...(project.space ? [["同步此项目全部在线会话到 T3", () => syncProjectToT3(project, true)]] : []),
        ] : []),
        [state.pinned.includes(project.id) ? "取消置顶" : "置顶项目", () => {
          if (!state.projects.some(item => item.id === project.id)) setProject(project, {});
          store({ pinned: toggle(model().pinned, project.id) });
        }],
        ["移动到分组…", () => popup("move-menu", { id: p.id })],
        ["更换图标…", () => popup("icon-menu", { id: p.id, target: "project" })],
        ...(project.folder ? [["复制项目路径", cx => cx.write_to_clipboard(project.folder)]] : []),
        ...(project.space ? [["工作区设置…", () => openOverlay({
          mod: "menu", kind: "popup", width: 215, height: 275, props: { tab: "space", target: { id: project.space.id } }
        })]] : []),
        ["从项目树移除", () => removeProject(project)]
      ];
    } else if (p.mode === "move-menu" && project) {
      const list = (parent, depth) => state.groups.filter(item => item.parent === parent)
        .flatMap(item => [[`${"　".repeat(depth)}${item.name}`, () => move(item.id)], ...list(item.id, depth + 1)]);
      const move = id => setProject(project, { group: id }, null, true);
      items = [["未分组", () => move(null)], ...list(null, 0)];
    } else if (p.mode === "group-menu" && group) {
      items = [
        ["添加项目…", () => popup("project-form", { title: "添加项目", group: group.id }, true)],
        ["新建子分组…", () => popup("group-form", { title: "新建子分组", parent: group.id }, true)],
        ["编辑分组与默认 Agent…", () => popup("group-form", { title: "编辑分组", id: group.id, name: group.name }, true)],
        ["更换图标…", () => popup("icon-menu", { id: p.id, target: "group" })],
        ["移除分组（保留项目）", () => removeGroup(group)]
      ];
    } else if (p.mode === "icon-menu") {
      const target = p.target === "group" ? group : project;
      if (target) {
        const currentIcon = PROJECT_ICONS.has(target.icon) ? target.icon : null;
        const useIcon = choice => {
          if (p.target === "group") {
            store({ groups: model().groups.map(item => item.id === target.id ? { ...item, icon: choice } : item) });
          } else if (choice || model().projects.some(item => item.id === target.id)) {
            setProject(target, { icon: choice });
          }
        };
        items = [
          ["自动", () => useIcon(null), null],
          ...Array.from(PROJECT_ICONS, ([id, [label]]) => [label, () => useIcon(id), id]),
        ].map(([label, action, id]) => [
          currentIcon === id ? label + " ✓" : label, action, id,
        ]);
      }
    } else if (p.mode === "filter-menu") {
      items = [["全部项目", "all"], ["有会话", "open"], ["已置顶", "pinned"]]
        .map(([label, value]) => [value === activeFilter ? `${label} ✓` : label, () => setShared("cli-projects.filter", value)]);
    }
    const choose = (index, cx) => {
      if (!items[index]) return;
      closeOverlay(p.overlay);
      items[index][1](cx);
    };
    return v_flex().id("project-menu").track_focus(this.menuFocus).max_h(p.mode === "icon-menu" || p.mode === "project-menu" ? 386 : 348).p(5).gap(2).overflow_y_scrollbar()
      .bg(t.popover).text_color(t.foreground).text_size(13)
      .on_key_down((e, cx) => {
        if (e.key === "escape") closeOverlay(p.overlay);
        else if (e.key === "enter") choose(this.menuIndex, cx);
        else if (items.length && e.key === "down") this.menuIndex = (this.menuIndex + 1) % items.length;
        else if (items.length && e.key === "up") this.menuIndex = (this.menuIndex + items.length - 1) % items.length;
        else return;
        cx.stop_propagation();
        cx.notify();
      })
      .children(items.map(([label, , choice], index) => button(`item-${index}`, label, h_flex().w_full().min_w(0).gap(7).items_center()
        .when(typeof choice === "string", el => el.child(avatarTile("", choice, 18)))
        .child(div().min_w(0).truncate().child(label)), (_e, cx) => choose(index, cx))
        .w_full().h(29).px(8).justify_start().when(index === this.menuIndex, el => el.bg(t.selected))));
  }

  select(project) {
    this.selected = project.space ? null : project.id;
    if (project.space && !project.space.active) run("space.select", { id: project.space.id });
  }

  finishDrag(group, target, before, cx) {
    const source = this.drag?.project;
    this.drag = null;
    if (!source || source.id === target || (target && source.group !== group)) return;
    if (before && !model().projects.some(project => project.id === before)) {
      const anchor = projectsWithSpaces(model(), spaces()).find(project => project.id === before);
      if (anchor) setProject(anchor, {});
    }
    setProject(source, { group }, before, true);
    cx.stop_propagation();
    cx.notify();
  }

  projectRow(project, depth, pinned, narrow, t) {
    const { space } = project;
    const id = `${pinned ? "pin" : "project"}-${project.id}`;
    const active = this.selected ? this.selected === project.id : Boolean(space?.active);
    const statusText = { blocked: "等待输入", working: "运行中", done: "已完成", idle: "空闲" }[space?.status];
    const title = [project.name, project.folder, launchLabel(project), statusText, space ? `${space.tabs.length} 个标签页` : "未启动"].filter(Boolean).join("\n");
    const stateIcon = statusGlyph(space?.status, t);
    const detail = active && !narrow ? [
      project.machine === "wsl" ? "WSL" : project.machine || "Windows",
      space?.branch,
      space ? String(space.tabs.length) + " 个标签页" : "未启动",
    ].filter(Boolean).join(" · ") : "";

    const browse = button(id, title,
      narrow
        ? h_flex().w_full().items_center().justify_center().relative()
            .child(projectTile(project))
            .when(Boolean(space?.status && space.status !== "idle"), row => row.child(
              div().size(6).rounded(3).absolute().top(-2).right(1).bg(t[space.status] ?? t.accent)))
        : h_flex().w_full().min_w(0).items_center().gap(7)
            .child(projectTile(project))
            .child(v_flex().flex_1().min_w(0).gap(1)
              .child(div().min_w(0).truncate().when(active, el => el.font_semibold())
                .text_color(space || active ? t.foreground : t.muted).child(displayName(project.name)))
              .when(Boolean(detail), el => el.child(div().min_w(0).truncate()
                .text_size(11).text_color(t.dim).child(detail))))
            .when(Boolean(stateIcon), row => row.child(stateIcon))
            .when(!detail && (space?.tabs.length ?? 0) > 1, row => row.child(
              div().flex_none().text_size(11).text_color(t.dim).child(String(space.tabs.length)))),
      (e, cx) => {
        if (e.click_count === 2) { this.selected = null; launch(project); }
        else this.select(project);
        cx.notify();
      })
      .h(detail ? 40 : 30)
      .when(narrow, el => el.w(32).px(0).justify_center())
      .when(!narrow, el => el.flex_1().min_w(0).px(9).justify_start())
      .selected(active)
      .tooltip(title)
      .on_mouse_down("right", () => popup("project-menu", { id: project.id }))
      .on_key_down((e, cx) => {
        if (e.keystroke === "shift-enter") launch(project);
        else if (e.keystroke === "shift-f10" || e.key === "menu") popup("project-menu", { id: project.id });
        else return;
        cx.stop_propagation();
      });

    return h_flex().id(`row-${id}`).h(detail ? 42 : 32).flex_none().items_center().min_w(0).gap(1).rounded(6).relative()
      .when(narrow, el => el.justify_center())
      .when(!narrow, el => el.ml(Math.min(4, depth) * 13))
      .when(active, el => el.bg(t.selected))
      .when(!narrow && !pinned, el => el
        .on_mouse_down("left", e => { this.drag = { project, y: e.position.y }; })
        .on_mouse_up("left", (e, cx) => {
          if (!this.drag || Math.abs(e.position.y - this.drag.y) < 5 || this.drag.project.id === project.id) return;
          const siblings = projectsWithSpaces(model(), spaces()).filter(item => item.group === project.group && item.id !== this.drag.project.id);
          const after = e.local_position && e.bounds && e.local_position.y > e.bounds.height / 2;
          const before = after ? siblings[siblings.findIndex(item => item.id === project.id) + 1]?.id : project.id;
          this.finishDrag(project.group, project.id, before, cx);
        }))
      .when(!narrow && depth > 0, el => el.child(treeGuide(t)))
      .child(browse)
      .when(active && !narrow, el => el.child(
        div().absolute().left(0).top(8).bottom(8).w(2).rounded(1).bg(t.accent)))
      .when(!narrow, el => el
        .child(actionIcon(`pin-${id}`, pinned ? "pin-off" : "pin", pinned ? "取消置顶" : "切换置顶", pinned ? t.accent : t.muted, (_e, cx) => {
          const state = model();
          if (!state.projects.some(item => item.id === project.id)) setProject(project, {});
          store({ pinned: toggle(model().pinned, project.id) });
          cx.notify();
        }))
        .child(actionIcon(`run-${id}`, "terminal", launchLabel(project), active ? t.foreground : t.muted, (_e, cx) => {
          this.selected = null;
          launch(project);
          cx.notify();
        })));
  }

  groupRow(group, depth, folded, count, active, t, fill) {
    const { id, name: label } = group;
    return button(`group-${id}`, `${folded ? "展开" : "收起"} ${label}`,
      h_flex().w_full().gap(7).items_center().min_w(0)
        .child(icon(folded ? "chevron-right" : "chevron-down", t.muted))
        .child(id === PINNED
          ? h_flex().size(22).rounded(5).flex_none().items_center().justify_center()
              .bg(t.working + "20").child(icon("pin", t.working))
          : avatarTile(label, group.icon, 22, PROJECT_ICONS.has(group.icon) ? undefined : fill))
        .child(div().flex_1().min_w(0).truncate().child(displayName(label)))
        .when(count > 0, el => el.child(div().px(5).py(1).rounded(4).flex_none()
          .bg(t.raised).text_size(10).text_color(t.muted).child(String(count)))),
      () => store({ collapsed: toggle(model().collapsed, id) }))
      .ml(Math.min(4, depth) * 13).h(30).flex_none().px(7).justify_start().relative()
      .when(depth > 0, el => el.child(treeGuide(t)))
      .text_size(12).when(active, el => el.font_medium()).text_color(active ? t.foreground : t.muted)
      .when(id !== PINNED, el => el
        .on_mouse_up("left", (e, cx) => {
          if (this.drag && Math.abs(e.position.y - this.drag.y) >= 5) this.finishDrag(id, null, null, cx);
        })
        .on_mouse_down("right", () => popup("group-menu", { id }))
        .on_key_down((e, cx) => {
          if (e.keystroke !== "shift-f10" && e.key !== "menu") return;
          popup("group-menu", { id }); cx.stop_propagation();
        }));
  }

  render() {
    const t = theme();
    const p = props() ?? {};
    if (p.mode?.endsWith("-form")) return this.form(p, t);
    if (p.mode) return this.menu(p, t);
    const narrow = isNarrowSidebar();
    const state = model();
    const live = spaces();
    const shown = live.find(space => space.active)?.id;
    if (shown !== this.shown) { this.selected = null; this.shown = shown; }
    const all = projectsWithSpaces(state, live);
    const filter = shared("cli-projects.filter") ?? "all";
    const projects = filter === "open" ? all.filter(item => item.space) : all;
    const pinned = state.pinned.map(id => projects.find(item => item.id === id)).filter(Boolean);
    const rows = [];
    const parents = new Map(state.groups.map(group => [group.id, group.parent]));
    const groupColors = new Map(state.groups.map((group, index) => [group.id, AVATAR_COLORS[index % AVATAR_COLORS.length]]));
    const groupCounts = new Map();
    const activeGroups = new Set();
    for (const project of projects) {
      const ancestors = new Set();
      for (let id = project.group; id && !ancestors.has(id); id = parents.get(id)) {
        ancestors.add(id);
        groupCounts.set(id, (groupCounts.get(id) ?? 0) + 1);
        if (project.space?.active) activeGroups.add(id);
      }
    }
    const section = (parent, depth) => {
      for (const group of state.groups.filter(item => item.parent === parent)) {
        const count = groupCounts.get(group.id) ?? 0;
        if (filter === "open" && count === 0) continue;
        const folded = state.collapsed.includes(group.id);
        rows.push(this.groupRow(group, depth, folded, count, activeGroups.has(group.id), t, groupColors.get(group.id)));
        if (!folded) section(group.id, depth + 1);
      }
      for (const project of projects.filter(item => item.group === parent)) {
        rows.push(this.projectRow(project, depth, false, false, t));
      }
    };
    if (narrow) {
      rows.push(...projects.filter(item => filter !== "pinned" || state.pinned.includes(item.id))
        .map(item => this.projectRow(item, 0, false, true, t)));
    } else {
      if (pinned.length || filter === "pinned") {
        const folded = state.collapsed.includes(PINNED);
        rows.push(this.groupRow({ id: PINNED, name: "置顶项目" }, 0, folded, pinned.length, pinned.some(item => item.space?.active), t));
        if (!folded) rows.push(...pinned.map(item => this.projectRow(item, 0, true, false, t)));
      }
      if (filter !== "pinned") section(null, 0);
    }
    const anyLoading = machines().some(machine => machine.layout === "loading");
    const header = h_flex().h(42).flex_none().items_center().gap(3)
      .when(narrow, el => el.w_full().justify_center())
      .when(!narrow, el => el.px(5)
        .child(div().pl(4).flex_1().min_w(0).truncate().text_size(14).font_semibold()
          .child(filter === "open" ? "有会话的项目" : filter === "pinned" ? "已置顶" : "项目"))
        .child(actionIcon("filter-project", "search", "筛选项目", t.muted, () => popup("filter-menu"), filter !== "all"))
        .child(actionIcon("new-group", "folder-plus", "新建分组", t.muted, () => popup("group-form", { title: "新建分组" }, true))))
      .child(actionIcon("new-project", "plus", "添加项目", t.foreground, () => popup("project-form", { title: "添加项目" }, true)));
    return v_flex().size_full().min_h(0).bg(t.chrome).px(narrow ? 0 : 10).text_size(13).text_color(t.foreground)
      .child(header)
      .child(v_flex().id("cli-project-scroll").flex_1().min_h(0).gap(2).pb(10).overflow_y_scrollbar().mode("hover").track_scroll(this.scroll)
        .on_window_mouse_up("left", (_e, cx) => { if (this.drag) cx.timer.after(0, () => { this.drag = null; }); })
        .children(rows)
        .when(!narrow && (rows.length === 0 || (filter === "pinned" && pinned.length === 0)),
          el => el.child(v_flex().px(8).py(7).gap(6).items_start()
            .child(div().text_color(t.muted).child(anyLoading ? "正在连接工作区…" : filter === "pinned" ? "还没有置顶项目" : filter === "open" ? "没有运行中的会话" : "点击 + 添加项目"))
            .when(filter !== "all" && !anyLoading, box => box.child(
              button("reset-filter", "显示全部项目", "显示全部项目", () => setShared("cli-projects.filter", "all"))
                .h(26).px(9).border_color(t.border).bg(t.surface).text_size(12))))));
  }
}
