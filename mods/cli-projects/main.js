import { View, div, svg, image } from "gpui-kit";
import { Button, Input, InputState, ScrollHandle, h_flex, v_flex } from "gpui-base";
import {
  agents,
  checking,
  closeOverlay,
  exec,
  focused,
  knownAgents,
  layout,
  machines,
  notify,
  openOverlay,
  panes,
  pickFolder,
  props,
  run,
  setAgentOrder,
  setShared,
  settings,
  shared,
  spaces,
  terminals,
  theme,
  window,
} from "herdr";
import { initial } from "./catalog.js";

const T3_SYNC_WRAPPER = 'exec "$HOME/.local/bin/herdr-t3-sync" "$@"';
const STATE = "cli-projects.catalog";
const VIEW_KEY = "cli-projects.view";
const SEARCH_OPEN_KEY = "cli-projects.searchOpen";
const SEARCH_QUERY_KEY = "cli-projects.searchQuery";
const mod = "cli-projects";
const stop = (_e, cx) => cx.stop_propagation();

const model = () => shared(STATE) ?? initial;
const store = patch => setShared(STATE, { ...model(), ...patch });
const toggle = (list, id) => list.includes(id) ? list.filter(item => item !== id) : [...list, id];

function kubaiUiPath(name) {
  const dark = settings()?.dark !== false;
  return `mods/cli-projects/icons/${dark ? "ui-dark" : "ui-light"}/${name}.svg`;
}

function kubaiUi(name, size = 15) {
  return image(kubaiUiPath(name)).w(size).h(size).flex_none();
}

function kubaiProj(name, size = 21) {
  return image(`mods/cli-projects/icons/project/${name}.svg`).w(size).h(size).flex_none();
}

function findNode(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = findNode(child, id);
    if (found) return found;
  }
  return null;
}

const isNarrowSidebar = () => (findNode(layout(), "sidebar")?.size?.px ?? Infinity) < 160;

function toggleSidebar() {
  const width = findNode(layout(), "sidebar")?.size?.px;
  const narrow = isNarrowSidebar();
  if (!narrow && Number.isFinite(width)) setShared("sidebar.width", width);
  setShared("sidebar.collapsed", !narrow);
  run("layout.resize", {
    id: "sidebar",
    px: narrow ? (shared("sidebar.width") ?? 272) : window()?.platform === "macos" ? 76 : 46,
  });
}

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
          body: "手机端进入该线程后可用 /resume 随时切换或拉起同目录任意会话",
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

function directoryKey(machine, folder) {
  let path = (folder ?? "").replace(/[\\/]+$/, "");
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
      id: space.id, name: space.name, folder: space.folder, machine: space.machine ?? "", group: null, tool: null, space,
    })));
}

function setProject(project, patch, before, clearGroup = false) {
  const state = model();
  const { space, ...entry } = { ...project, ...patch };
  const updated = state.projects.filter(item => item.id !== entry.id);
  const index = before
    ? updated.findIndex(item => item.id === before)
    : clearGroup ? -1 : state.projects.findIndex(item => item.id === entry.id);
  updated.splice(index < 0 ? updated.length : index, 0, entry);
  store({ projects: updated, ...(clearGroup ? { collapsed: state.collapsed.filter(id => id !== entry.group) } : {}) });
}

function removeProject(project) {
  const state = model();
  const key = directoryKey(project.machine, project.folder);
  store({
    projects: state.projects.filter(item => item.id !== project.id),
    pinned: (state.pinned ?? []).filter(id => id !== project.id),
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
  const heights = {
    "project-form": 460,
    "group-form": 300,
    "agent-form": 256,
    "project-menu": 332,
    "group-menu": 208,
    "icon-menu": 392,
  };
  openOverlay({
    mod,
    kind: dialog ? "dialog" : "popup",
    width: dialog ? 460 : 246,
    height: heights[mode] ?? (dialog ? 360 : 320),
    props: { mode, ...data },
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
        notify({
          title: agentName(project.tool) + " 当前不可用",
          body: "请在项目菜单里更换默认 Agent，或新建普通终端。",
          level: "warning",
        });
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

const LEADING_EMOJI = /^(?:[#*0-9]\uFE0F?\u20E3|\p{Regional_Indicator}{2}|\p{Extended_Pictographic}\uFE0F?[\p{Emoji_Modifier}\u{E0020}-\u{E007F}]*(?:\u200D\p{Extended_Pictographic}\uFE0F?\p{Emoji_Modifier}?)*)/u;

const KUBAI_PROJECT_ICONS = [
  ["sparkles", "智能项目"],
  ["code", "代码仓库"],
  ["terminal", "命令行"],
  ["bot", "AI Agent"],
  ["smartphone", "移动协同"],
  ["cpu", "系统硬件"],
  ["database", "数据后端"],
  ["server", "服务器"],
  ["globe", "Web 服务"],
  ["wrench", "工具脚本"],
  ["rocket", "实验项目"],
  ["git-branch", "Git 仓库"],
  ["layers", "工作台"],
  ["folder", "目录"],
];
const KUBAI_ICON_SET = new Set(KUBAI_PROJECT_ICONS.map(([id]) => id));
const LEGACY_ICON_MAP = {
  python: "code",
  java: "cpu",
  git: "git-branch",
  codex: "sparkles",
  claude: "bot",
  antigravity: "rocket",
};
const AUTO_FALLBACK_ICONS = ["sparkles", "code", "cpu", "database", "wrench", "rocket", "terminal", "globe", "server", "layers"];

function pickProjectIconKey(project) {
  const raw = project.icon;
  if (raw && KUBAI_ICON_SET.has(raw)) return raw;
  if (raw && LEGACY_ICON_MAP[raw]) return LEGACY_ICON_MAP[raw];
  const text = `${project.name ?? ""} ${project.folder ?? ""}`.toLowerCase();
  if (/herdr|workbench|anywhere/.test(text)) return "sparkles";
  if (/t3|bridge|mobile|phone|app/.test(text)) return "smartphone";
  if (/agent|codex|claude|agy|ai|llm|bot/.test(text)) return "bot";
  if (/data|sql|db|redis|pg|mongo|pipeline|etl/.test(text)) return "database";
  if (/iot|plc|modbus|opc|furnace|sensor|rust|cpp|sys/.test(text)) return "cpu";
  if (/web|site|docs|front|ui|next|vue|react/.test(text)) return "globe";
  if (/server|api|backend|cloud|docker|k8s/.test(text)) return "server";
  if (/tool|script|cli|skill|hook|util|vault|pass/.test(text)) return "wrench";
  if (/demo|test|lab|sandbox|game|hello/.test(text)) return "rocket";
  if (project.space?.branch) return "git-branch";
  let hash = 0;
  for (const ch of String(project.name || "p")) hash = (Math.imul(31, hash) + ch.codePointAt(0)) >>> 0;
  return AUTO_FALLBACK_ICONS[hash % AUTO_FALLBACK_ICONS.length];
}

function displayName(name) {
  const emoji = LEADING_EMOJI.exec(name ?? "")?.[0];
  return emoji ? name.slice(emoji.length).trimStart() || name : name;
}

function statusGlyph(status, t) {
  if (!status) return null;
  if (status === "working") return svg("mods/workspace-chrome/spinner.svg").size(12).flex_none().text_color(t.working).spin(900);
  if (status === "blocked") {
    return div().size(15).rounded(4).flex_none().flex().items_center().justify_center()
      .bg(t.blocked + "28").text_size(10.5).font_bold().text_color(t.blocked).child("!");
  }
  if (status === "done") return div().size(7).rounded(4).flex_none().bg(t.done);
  if (status === "idle") return div().size(7).rounded(4).flex_none().border(1.5).border_color(t.idle ?? t.dim);
  return null;
}

// Live agents helpers (for L2 "动态" tab)
const cleanAgentTitle = s => (s ?? "")
  .replace(/^(?:\[ [!.] \] |[✋⏳]\uFE0F?(?=\s)|(?!(?:\p{Emoji}\uFE0F|[#*]\u20E3))[^\p{L}\p{N}\p{Ps}\p{Pi}\p{Emoji_Presentation}])+/u, "")
  .trim();
const RANK = { blocked: 4, done: 3, working: 2, idle: 1 };
const SECTION_LABEL = { 4: "待确认", 3: "已完成", 2: "运行中", 1: "空闲" };
const SECTION_STATUS = { 4: "blocked", 3: "done", 2: "working", 1: "idle" };

function leadPanesMap(all) {
  const leads = new Map();
  for (const p of all) {
    if (!p.terminal) continue;
    const cur = leads.get(p.tab);
    if (!cur || (!cur.program?.agent && (p.program?.agent || (!cur.focused && p.focused)))) leads.set(p.tab, p);
  }
  return leads;
}

function agentTitle(tab, lead) {
  const prog = lead?.program?.name;
  const live = cleanAgentTitle(lead?.title);
  const isPath = /^[~/]|^[A-Za-z]:\\/.test((lead?.title ?? "").replace(/^[^\p{L}\p{N}~/]+/u, ""));
  const telling = live && live !== (lead?.terminal ?? lead?.address) && live !== prog && !isPath
    && !live.includes("@") && live.toLowerCase() !== lead?.program?.key;
  return (tab.name === prog || !tab.named) && telling ? live : tab.name;
}

function programIcon(prog, size, color) {
  if (!prog?.icon) return kubaiUi("bot", size);
  return prog.tint ? svg(prog.icon).size(size).flex_none().text_color(color) : image(prog.icon).w(size).h(size).flex_none();
}

function durationText(ms) {
  if (!Number.isFinite(ms) || ms < 0) return "";
  const m = Math.floor(ms / 60000);
  if (m < 1) return "<1m";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h}h` : `${Math.floor(h / 24)}d`;
}

export default class ProjectSidebar extends View {
  init(_props, cx) {
    const p = props() ?? {};
    this.scroll = ScrollHandle.new();
    this.hoveredId = null;
    this.focusedField = null;
    this.foldedLive = new Set();
    this.lastSearchOpen = Boolean(shared(SEARCH_OPEN_KEY));
    try { this.changed = JSON.parse(localStorage.getItem("cli-projects.agentChanged") ?? "{}"); } catch { this.changed = {}; }
    if (!this.changed || typeof this.changed !== "object" || Array.isArray(this.changed)) this.changed = {};

    if (p.mode === "brand") return;

    if (!p.mode) {
      this.searchInput = InputState.new({
        value: String(shared(SEARCH_QUERY_KEY) ?? ""),
        placeholder: "搜索项目或分组…",
      });
      this.searchInput.on("change", (_e, changeCx) => {
        setShared(SEARCH_QUERY_KEY, this.searchInput.value());
        changeCx.notify();
      });
      if (!checking()) cx.timer.every(30000, tickCx => tickCx.notify());
      return;
    }

    if (p.mode.endsWith("-form")) {
      const state = model();
      const group = state.groups.find(item => item.id === p.id);
      const project = p.mode === "agent-form" ? projectsWithSpaces(state, spaces()).find(item => item.id === p.id) : null;
      this.machine = project?.machine ?? p.machine ?? spaces().find(space => space.active)?.machine
        ?? machines().find(item => item.name === "wsl")?.name ?? "";
      this.tool = p.mode === "agent-form" ? (project?.tool ?? null) : groupTool(state, p.id ?? p.group ?? p.parent);
      this.pickedIcon = p.mode === "project-form" ? "sparkles" : null;
      this.agentProject = project;
      this.agents = [];
      this.agentRequest = 0;
      this.loadAgents(cx);
      if (p.mode === "agent-form") return;

      this.name = InputState.new({
        value: group?.name ?? p.name ?? "",
        placeholder: p.mode === "group-form" ? "分组名称（目录名）" : "项目名称（留空默认目录名）",
      });
      this.name.on("submit", (_e, submitCx) => this.submit(submitCx));
      this.name.on("focus", (_e, focusCx) => { this.focusedField = "name"; focusCx.notify(); });
      this.name.on("blur", (_e, blurCx) => { if (this.focusedField === "name") { this.focusedField = null; blurCx.notify(); } });

      if (p.mode === "project-form") {
        this.folder = InputState.new({
          value: p.folder ?? "",
          placeholder: "/home/… 或 C:\\…",
        });
        this.folder.on("submit", (_e, submitCx) => this.submit(submitCx));
        this.folder.on("focus", (_e, focusCx) => { this.focusedField = "folder"; focusCx.notify(); });
        this.folder.on("blur", (_e, blurCx) => { if (this.focusedField === "folder") { this.focusedField = null; blurCx.notify(); } });
      }
      this.name.focus();
      cx.timer.after(250, () => this.name?.focus());
      return;
    }

    this.menuFocus = cx.focus_handle();
    this.menuFocus.focus();
    this.menuIndex = 0;
  }

  trackAgents(list, now) {
    let dirty = false;
    for (const a of list) {
      const s = a.status === "done" ? "idle" : a.status;
      if (this.changed[a.address]?.s === s) continue;
      this.changed[a.address] = { s, at: now };
      dirty = true;
    }
    if (!dirty) return;
    const listed = new Set(list.map(a => a.address));
    for (const [k, c] of Object.entries(this.changed)) {
      if (!listed.has(k) && now - c.at > 30 * 86400000) delete this.changed[k];
    }
    try { localStorage.setItem("cli-projects.agentChanged", JSON.stringify(this.changed)); } catch {}
  }

  loadAgents(cx) {
    const request = ++this.agentRequest;
    const target = this.machine || null;
    this.agents = [];
    this.agentsLoading = true;
    this.agentsError = false;
    cx.spawn(async taskCx => {
      try {
        const list = await knownAgents({ on: target });
        if (request !== this.agentRequest) return;
        this.agents = list.filter(item => item.run?.length);
      } catch {
        if (request !== this.agentRequest) return;
        this.agents = [];
        this.agentsError = true;
      } finally {
        if (request === this.agentRequest) {
          this.agentsLoading = false;
          taskCx.notify();
        }
      }
    });
  }

  agentChoices(p, t) {
    const installed = (this.agents ?? []).filter(item => item.installed);
    const options = [
      ...(p.mode === "group-form" ? [[undefined, "不指定"], [null, "普通终端"]] : [[null, "普通终端"]]),
      ...installed.map(item => [item.key, item.name]),
    ];
    if (this.tool && !options.some(([key]) => key === this.tool)) options.push([this.tool, agentName(this.tool) + "（未安装）"]);
    const label = p.mode === "group-form" ? "组内默认启动" : p.mode === "agent-form" ? "选择启动 Agent" : "默认启动方式";
    return v_flex().gap(6)
      .child(div().text_size(11.5).font_medium().text_color(t.muted).child(label))
      .child(h_flex().gap(6).flex_wrap().items_center()
        .children(options.map(([key, text], index) => {
          const on = key === this.tool;
          return button(`tool-${index}`, text, text, (_e, cx) => {
            this.tool = key;
            cx.notify();
          }).h(27).px(10).text_size(12).disabled(Boolean(this.browsing)).selected(on)
            .border_color(on ? t.accent : t.border)
            .bg(on ? t.selected : t.surface)
            .text_color(on ? t.foreground : t.muted);
        }))
        .when(Boolean(this.agentsLoading), el => el.child(div().text_size(11.5).text_color(t.dim).child("正在读取环境…")))
        .when(Boolean(this.agentsError), el => el.child(div().text_size(11.5).text_color(t.blocked).child("无法读取 Agent 列表"))));
  }

  browseFolder(cx) {
    if (this.browsing) return;
    this.browsing = true;
    this.error = null;
    cx.notify();
    cx.spawn(async taskCx => {
      try {
        const picked = await pickFolder({ prompt: "选择项目目录" });
        if (!picked) return;
        let folder = picked;
        if (this.machine === "wsl") {
          const converted = await exec("wslpath", ["-u", picked], { on: "wsl", timeout: 5000 });
          if (converted.code !== 0 || !converted.stdout.trim()) {
            this.error = "无法将选择的目录转换为 WSL 路径";
            return;
          }
          folder = converted.stdout.trim();
        }
        this.folder.set_value(folder);
        if (!this.name.value().trim()) {
          const base = folder.replace(/[\\/]+$/, "").split(/[\\/]/).pop();
          if (base) this.name.set_value(base);
        }
      } catch {
        this.error = "无法打开系统目录选择器";
      } finally {
        this.browsing = false;
        taskCx.notify();
      }
    });
  }

  submit(cx) {
    if (this.browsing) return;
    const p = props() ?? {};
    const state = model();
    if (p.mode === "agent-form") {
      if (this.agentProject) {
        setProject(this.agentProject, { tool: this.tool });
        launch({ ...this.agentProject, tool: this.tool });
      }
      closeOverlay(p.overlay);
      return;
    }
    const name = this.name.value().trim();
    if (p.mode === "group-form") {
      if (!name) { this.error = "请输入分组名称"; cx.notify(); return; }
      const patch = group => {
        const next = { ...group, name };
        if (this.tool === undefined) delete next.tool;
        else next.tool = this.tool;
        return next;
      };
      store({
        groups: p.id
          ? state.groups.map(group => group.id === p.id ? patch(group) : group)
          : [...state.groups, patch({ id: "g-" + Date.now(), parent: p.parent ?? null })],
      });
      closeOverlay(p.overlay);
      return;
    }
    const folder = this.folder.value().trim();
    if (!folder) { this.error = "请输入项目路径"; cx.notify(); return; }
    const label = name || folder.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || folder;
    const id = "p-" + Date.now();
    const key = directoryKey(this.machine, folder);
    store({
      projects: [...state.projects, {
        id, name: label, folder, machine: this.machine, group: p.group ?? null, tool: this.tool, icon: this.pickedIcon,
      }],
      collapsed: state.collapsed.filter(item => item !== p.group),
      hiddenDirectories: (state.hiddenDirectories ?? []).filter(item => item !== key),
    });
    closeOverlay(p.overlay);
  }

  renderBrand(t) {
    const narrow = isNarrowSidebar();
    const searchOpen = Boolean(shared(SEARCH_OPEN_KEY));
    // Inside window_drag: true, use div().id(...) + stop_propagation on mouse_down (matching workspace-chrome/main.js).
    const toolBtn = (id, iconName, tip, action, active = false) =>
      div().id(id).size(26).flex_none().flex().items_center().justify_center().rounded(6).cursor_pointer()
        .border_1().border_color(active ? t.accent : "#00000000")
        .bg(active ? t.selected : "#00000000")
        .hover(s => s.bg(active ? t.selected : t.hover))
        .tooltip(tip)
        .on_mouse_down("left", stop)
        .on_click(action)
        .child(kubaiUi(iconName, 15));

    if (narrow) {
      return h_flex().id("brand-bar").size_full().items_center().justify_center().bg(t.chrome)
        .when(!(window()?.platform === "macos"), el => el.child(toolBtn("sidebar-toggle", "sidebar", "展开侧栏", () => toggleSidebar())));
    }

    return h_flex().id("brand-bar").size_full().items_center().justify_between().bg(t.chrome).pl(12).pr(8).gap(4)
      .when(window()?.platform === "macos" && !window()?.fullscreen, el => el.pl(76))
      .child(h_flex().min_w(0).items_center().gap(7)
        .child(kubaiProj("layers", 20))
        .child(div().text_size(13.5).font_semibold().text_color(t.foreground).truncate().child("Herdr")))
      .child(h_flex().flex_none().items_center().gap(2)
        .child(toolBtn("brand-search", "search", searchOpen ? "收起搜索" : "搜索项目", () => {
          const next = !Boolean(shared(SEARCH_OPEN_KEY));
          setShared(SEARCH_OPEN_KEY, next);
          if (!next) setShared(SEARCH_QUERY_KEY, "");
        }, searchOpen))
        .child(toolBtn("brand-new-group", "folder-plus", "新建分组（添加目录）", () => popup("group-form", { title: "新建分组" }, true)))
        .child(toolBtn("brand-new-project", "circle-plus", "添加项目", () => popup("project-form", { title: "添加项目" }, true)))
        .child(toolBtn("brand-collapse", "sidebar", "折叠侧栏", () => toggleSidebar())));
  }

  form(p, t) {
    const field = (state, key) => Input.new(state)
      .h(34).px(10).rounded(7).border_1()
      .border_color(this.focusedField === key ? t.accent : t.input)
      .bg(t.background).text_color(t.foreground);
    const iconChoices = KUBAI_PROJECT_ICONS.slice(0, 11);

    return v_flex().size_full().min_h(0).bg(t.popover).text_color(t.foreground).text_size(13)
      .on_key_down(e => { if (e.key === "escape") closeOverlay(p.overlay); })
      .child(h_flex().flex_none().px(16).pt(14).pb(10).justify_between().items_center().border_b(1).border_color(t.border)
        .child(div().text_size(15).font_semibold().child(p.title))
        .child(div().id("form-close").size(24).flex().items_center().justify_center().rounded(5).cursor_pointer()
          .text_color(t.muted).hover(s => s.bg(t.hover).text_color(t.foreground))
          .on_click(() => closeOverlay(p.overlay))
          .child(svg("mods/pane/close.svg").size(12))))
      .child(v_flex().id("form-body").flex_1().min_h(0).px(16).py(12).gap(11).overflow_y_scrollbar()
        .when(Boolean(this.name), el => el.child(v_flex().gap(4)
          .child(div().text_size(11.5).font_medium().text_color(t.muted).child(p.mode === "group-form" ? "分组名称（目录名）" : "项目名称"))
          .child(field(this.name, "name").accessibility_label("名称"))))
        .when(Boolean(this.agentProject), el => el.child(div().text_color(t.muted).truncate().child(this.agentProject.name)))
        .when(Boolean(this.folder), el => el
          .child(v_flex().gap(4)
            .child(div().text_size(11.5).font_medium().text_color(t.muted).child("项目目录"))
            .child(h_flex().items_center().gap(7)
              .child(field(this.folder, "folder").flex_1().min_w(0).accessibility_label("项目目录"))
              .when(!this.machine || this.machine === "wsl", row => row.child(
                button("browse", "浏览文件夹", "浏览…", (_e, cx) => this.browseFolder(cx))
                  .h(34).px(11).flex_none().border_color(t.input).bg(t.surface).disabled(Boolean(this.browsing))))))
          .child(v_flex().gap(5)
            .child(div().text_size(11.5).font_medium().text_color(t.muted).child("运行环境"))
            .child(h_flex().gap(6).items_center()
              .children(machines().map(machine => {
                const value = machine.name ?? "";
                const on = value === this.machine;
                return button(`machine-${value}`, value || "本机", value || "本机", (_e, cx) => {
                  if (this.machine !== value) {
                    this.machine = value;
                    this.loadAgents(cx);
                    cx.notify();
                  }
                }).h(27).px(10).text_size(12).disabled(Boolean(this.browsing)).selected(on)
                  .border_color(on ? t.accent : t.border)
                  .bg(on ? t.selected : t.surface)
                  .text_color(on ? t.foreground : t.muted);
              }))))
          .child(v_flex().gap(5)
            .child(div().text_size(11.5).font_medium().text_color(t.muted).child("Kubai 项目图标"))
            .child(h_flex().gap(5).flex_wrap()
              .children(iconChoices.map(([id, label]) => {
                const on = this.pickedIcon === id;
                return button(`pick-ico-${id}`, label, kubaiProj(id, 19), (_e, cx) => {
                  this.pickedIcon = id;
                  cx.notify();
                }).size(32).px(0).justify_center().tooltip(label)
                  .border_color(on ? t.accent : t.border)
                  .bg(on ? t.selected : t.surface);
              })))))
        .child(this.agentChoices(p, t))
        .when(Boolean(this.error), el => el.child(div().text_size(12).text_color(t.blocked).child(this.error))))
      .child(h_flex().flex_none().px(16).py(11).justify_end().gap(8).border_t(1).border_color(t.border)
        .child(button("cancel", "取消", "取消", () => closeOverlay(p.overlay))
          .h(30).px(12).border_color(t.border).bg(t.surface))
        .child(button("save", "保存", "保存", (_e, cx) => this.submit(cx))
          .h(30).px(14).bg(t.solid).text_color(t.solid_foreground).hover(s => s.bg(t.solid)).disabled(Boolean(this.browsing))));
  }

  menu(p, t) {
    const state = model();
    const project = projectsWithSpaces(state, spaces()).find(item => item.id === p.id);
    const group = state.groups.find(item => item.id === p.id);
    let entries = [];

    if (p.mode === "project-menu" && project) {
      entries = [
        { type: "item", label: launchLabel(project), icon: "terminal", action: () => launch(project) },
        { type: "item", label: "选择 Agent 启动…", icon: "bot", action: () => popup("agent-form", { title: "选择启动 Agent", id: p.id }, true) },
        ...(project.tool ? [{ type: "item", label: "新建普通终端", icon: "code", action: () => launch(project, true) }] : []),
        ...(project.machine === "wsl" && project.folder ? [
          { type: "sep" },
          { type: "item", label: "接入 T3（手机 /resume）", icon: "smartphone", action: () => syncProjectToT3(project, false) },
          ...(project.space ? [{ type: "item", label: "同步全部在线会话到 T3", icon: "zap", action: () => syncProjectToT3(project, true) }] : []),
        ] : []),
        { type: "sep" },
        { type: "item", label: "移动到分组…", icon: "folder", action: () => popup("move-menu", { id: p.id }) },
        { type: "item", label: "更换 Kubai 图标…", icon: "sparkles", action: () => popup("icon-menu", { id: p.id, target: "project" }) },
        ...(project.folder ? [{ type: "item", label: "复制项目路径", icon: "file-code", action: cx => cx.write_to_clipboard(project.folder) }] : []),
        ...(project.space ? [{
          type: "item", label: "工作区设置…", icon: "settings",
          action: () => openOverlay({ mod: "menu", kind: "popup", width: 215, height: 275, props: { tab: "space", target: { id: project.space.id } } }),
        }] : []),
        { type: "sep" },
        { type: "item", label: "从项目树移除", danger: true, action: () => removeProject(project) },
      ];
    } else if (p.mode === "move-menu" && project) {
      const list = (parent, depth) => state.groups.filter(item => item.parent === parent)
        .flatMap(item => [
          { type: "item", label: `${"　".repeat(depth)}${item.name}`, icon: "folder", action: () => setProject(project, { group: item.id }, null, true) },
          ...list(item.id, depth + 1),
        ]);
      entries = [
        { type: "item", label: "未分组", icon: "layers", action: () => setProject(project, { group: null }, null, true) },
        ...list(null, 0),
      ];
    } else if (p.mode === "group-menu" && group) {
      entries = [
        { type: "item", label: "添加项目到本目录…", icon: "circle-plus", action: () => popup("project-form", { title: "添加项目", group: group.id }, true) },
        { type: "item", label: "新建子分组…", icon: "folder-plus", action: () => popup("group-form", { title: "新建子分组", parent: group.id }, true) },
        { type: "item", label: "编辑分组与默认启动…", icon: "settings", action: () => popup("group-form", { title: "编辑分组", id: group.id, name: group.name }, true) },
        { type: "sep" },
        { type: "item", label: "移除分组（保留项目）", danger: true, action: () => removeGroup(group) },
      ];
    } else if (p.mode === "icon-menu") {
      const target = p.target === "group" ? group : project;
      if (target) {
        const current = KUBAI_ICON_SET.has(target.icon) ? target.icon : null;
        const useIcon = choice => {
          if (p.target === "group") {
            store({ groups: model().groups.map(item => item.id === target.id ? { ...item, icon: choice } : item) });
          } else if (choice || model().projects.some(item => item.id === target.id)) {
            setProject(target, { icon: choice });
          }
        };
        entries = [
          { type: "item", label: current === null ? "自动匹配 ✓" : "自动匹配", icon: "sparkles", action: () => useIcon(null) },
          { type: "sep" },
          ...KUBAI_PROJECT_ICONS.map(([id, label]) => ({
            type: "item",
            label: current === id ? `${label} ✓` : label,
            projIcon: id,
            action: () => useIcon(id),
          })),
        ];
      }
    }

    const actionEntries = entries.filter(e => e.type === "item");
    const choose = (index, cx) => {
      const entry = actionEntries[index];
      if (!entry) return;
      closeOverlay(p.overlay);
      entry.action(cx);
    };

    let itemIdx = -1;
    return v_flex().id("project-menu").track_focus(this.menuFocus).max_h(386).p(6).gap(2).overflow_y_scrollbar()
      .bg(t.popover).text_color(t.foreground).text_size(12.5)
      .on_key_down((e, cx) => {
        if (e.key === "escape") closeOverlay(p.overlay);
        else if (e.key === "enter") choose(this.menuIndex, cx);
        else if (actionEntries.length && e.key === "down") this.menuIndex = (this.menuIndex + 1) % actionEntries.length;
        else if (actionEntries.length && e.key === "up") this.menuIndex = (this.menuIndex + actionEntries.length - 1) % actionEntries.length;
        else return;
        cx.stop_propagation();
        cx.notify();
      })
      .children(entries.map((entry, idx) => {
        if (entry.type === "sep") return div().id(`sep-${idx}`).h(1).w_full().my(3).bg(t.border);
        const myIndex = ++itemIdx;
        return button(`item-${myIndex}`, entry.label, h_flex().w_full().min_w(0).gap(8).items_center()
          .when(Boolean(entry.projIcon), el => el.child(kubaiProj(entry.projIcon, 18)))
          .when(Boolean(entry.icon), el => el.child(kubaiUi(entry.icon, 14)))
          .child(div().min_w(0).truncate().text_color(entry.danger ? t.blocked : t.foreground).child(entry.label)),
          (_e, cx) => choose(myIndex, cx))
          .w_full().h(29).px(8).justify_start()
          .when(myIndex === this.menuIndex, el => el.bg(t.selected));
      }));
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

  projectRow(project, depth, narrow, t) {
    const { space } = project;
    const id = `project-${project.id}`;
    const active = this.selected ? this.selected === project.id : Boolean(space?.active);
    const hovered = this.hoveredId === project.id;
    const iconKey = pickProjectIconKey(project);
    const statusText = { blocked: "等待确认", working: "运行中", done: "已完成", idle: "空闲" }[space?.status];
    const tip = [project.name, project.folder, statusText, space ? `${space.tabs.length} 个会话` : "未启动"].filter(Boolean).join("\n");
    const stateIcon = statusGlyph(space?.status, t);
    const tabCount = space?.tabs?.length ?? 0;
    const detail = active && !narrow ? [
      project.machine === "wsl" ? "WSL" : project.machine || "Windows",
      space?.branch,
      tabCount ? `${tabCount} 会话` : "未启动",
    ].filter(Boolean).join(" · ") : "";

    if (narrow) {
      return h_flex().id(`row-${id}`).h(36).flex_none().items_center().justify_center()
        .child(div().id(id).size(34).flex().items_center().justify_center().rounded(8).relative().cursor_pointer()
          .when(active, el => el.bg(t.selected))
          .hover(s => s.bg(active ? t.selected : t.hover))
          .tooltip(tip)
          .on_click((e, cx) => {
            if (e.click_count === 2) { this.selected = null; launch(project); }
            else this.select(project);
            cx.notify();
          })
          .on_mouse_down("right", (_e, cx) => { cx.stop_propagation(); popup("project-menu", { id: project.id }); })
          .child(kubaiProj(iconKey, 21))
          .when(Boolean(space?.status && space.status !== "idle"), row => row.child(
            div().size(6).rounded_full().absolute().top(3).right(3).bg(t[space.status] ?? t.accent))));
    }

    const rowHeight = detail ? 44 : 34;

    return h_flex().id(`row-${id}`).h(rowHeight).flex_none().items_center().min_w(0).rounded(8).relative()
      .ml(Math.min(4, depth) * 12).px(8).gap(8).cursor_pointer()
      .bg(active ? t.selected : hovered ? t.hover : "#00000000")
      .tooltip(tip)
      .on_hover((on, cx) => {
        if (on) this.hoveredId = project.id;
        else if (this.hoveredId === project.id) this.hoveredId = null;
        cx.notify();
      })
      .on_mouse_down("left", e => { this.drag = { project, y: e.position.y }; })
      .on_mouse_up("left", (e, cx) => {
        if (!this.drag || Math.abs(e.position.y - this.drag.y) < 5 || this.drag.project.id === project.id) return;
        const siblings = projectsWithSpaces(model(), spaces()).filter(item => item.group === project.group && item.id !== this.drag.project.id);
        const after = e.local_position && e.bounds && e.local_position.y > e.bounds.height / 2;
        const before = after ? siblings[siblings.findIndex(item => item.id === project.id) + 1]?.id : project.id;
        this.finishDrag(project.group, project.id, before, cx);
      })
      .on_click((e, cx) => {
        if (e.click_count === 2) { this.selected = null; launch(project); }
        else this.select(project);
        cx.notify();
      })
      .on_mouse_down("right", (_e, cx) => { cx.stop_propagation(); popup("project-menu", { id: project.id }); })
      .when(active, el => el.child(div().absolute().left(0).top(8).bottom(8).w(2.5).rounded(2).bg(t.accent)))
      .child(kubaiProj(iconKey, 21))
      .child(v_flex().flex_1().min_w(0).gap(1)
        .child(div().min_w(0).truncate().text_size(12.8).when(active, el => el.font_semibold())
          .text_color(space || active ? t.foreground : t.muted).child(displayName(project.name)))
        .when(Boolean(detail), el => el.child(div().min_w(0).truncate().text_size(10.8).text_color(t.dim).child(detail))))
      .when(!hovered && Boolean(stateIcon || tabCount > 0), el => el.child(h_flex().flex_none().items_center().gap(5)
        .when(Boolean(stateIcon), box => box.child(stateIcon))
        .when(!detail && tabCount > 0, box => box.child(div().px(5).py(1).rounded(99).bg(t.raised).text_size(10).text_color(t.dim).child(String(tabCount))))))
      .when(hovered, el => el.child(div().id(`more-${id}`).size(22).flex_none().flex().items_center().justify_center().rounded(5).cursor_pointer()
        .text_color(t.muted).hover(s => s.bg(t.raised).text_color(t.foreground))
        .tooltip("项目操作")
        .on_mouse_down("left", stop)
        .on_click((_e, cx) => { cx.stop_propagation(); popup("project-menu", { id: project.id }); })
        .child(h_flex().gap(2).items_center().children([0, 1, 2].map(() => div().size(2.5).rounded_full().bg(t.muted))))));
  }

  groupRow(group, depth, folded, count, active, t) {
    const { id, name: label } = group;
    return button(`group-${id}`, `${folded ? "展开" : "收起"} ${label}`,
      h_flex().w_full().gap(6).items_center().min_w(0)
        .child(svg(`mods/workspace-chrome/chevron-${folded ? "right" : "down"}.svg`).size(12).flex_none().text_color(t.dim))
        .child(kubaiUi(folded ? "folder" : "folder-open", 15))
        .child(div().flex_1().min_w(0).truncate().child(displayName(label)))
        .when(count > 0, el => el.child(div().px(5).py(1).rounded(99).flex_none()
          .bg(t.raised).text_size(10).text_color(t.dim).child(String(count)))),
      () => store({ collapsed: toggle(model().collapsed, id) }))
      .ml(Math.min(4, depth) * 12).h(29).flex_none().px(7).justify_start().rounded(7)
      .text_size(12).when(active, el => el.font_medium()).text_color(active ? t.foreground : t.muted)
      .on_mouse_up("left", (e, cx) => {
        if (this.drag && Math.abs(e.position.y - this.drag.y) >= 5) this.finishDrag(id, null, null, cx);
      })
      .on_mouse_down("right", (_e, cx) => { cx.stop_propagation(); popup("group-menu", { id }); });
  }

  renderLiveTab(t, now) {
    const listRaw = agents();
    const allTerms = terminals();
    const shownAgent = focused()?.agent;
    this.trackAgents(listRaw, now);

    const listedMap = new Map(listRaw.map(a => [a.address, a.status]));
    const kidStatus = k => listedMap.has(k.address) ? listedMap.get(k.address) : (k.status === "error" ? "blocked" : k.status === "done" ? "idle" : k.status);
    const subTree = addr => allTerms.filter(k => k.parent === addr && k.state === "live");

    const nested = new Set(listRaw.flatMap(a => subTree(a.address).map(k => k.address)));
    const list = listRaw
      .filter(a => !nested.has(a.address))
      .sort((x, y) => (RANK[y.status] ?? 0) - (RANK[x.status] ?? 0) || (this.changed[y.address]?.at ?? 0) - (this.changed[x.address]?.at ?? 0) || y.seq - x.seq);
    setAgentOrder(list.map(a => a.address));

    if (list.length === 0) {
      return v_flex().w_full().px(12).py(20).gap(6).items_center()
        .child(kubaiUi("bot", 22))
        .child(div().text_size(12.5).text_color(t.muted).child("当前没有活跃 Agent"))
        .child(div().text_size(11).text_color(t.dim).child("在任意项目中启动 Codex / Claude / AGY 后会实时汇总在这里"));
    }

    const leads = leadPanesMap(panes());
    const tabMap = new Map(spaces().flatMap(s => s.tabs).map(tab => [tab.id, tab]));
    const sections = [];
    for (const rank of [4, 2, 3, 1]) {
      const members = list.filter(a => (RANK[a.status] ?? 1) === rank);
      if (members.length) sections.push({ rank, label: SECTION_LABEL[rank], status: SECTION_STATUS[rank], members });
    }

    const rows = [];
    for (const sec of sections) {
      const secKey = `sec-${sec.rank}`;
      const folded = this.foldedLive.has(secKey);
      const secColor = sec.status === "idle" ? t.dim : (t[sec.status] ?? t.dim);
      rows.push(h_flex().id(secKey).h(26).px(8).mt(rows.length ? 6 : 0).gap(6).items_center().rounded(6).cursor_pointer()
        .hover(s => s.bg(t.hover))
        .on_click((_e, cx) => {
          folded ? this.foldedLive.delete(secKey) : this.foldedLive.add(secKey);
          cx.notify();
        })
        .child(div().size(6).rounded_full().bg(secColor))
        .child(div().flex_1().text_size(11).font_semibold().text_color(secColor).child(sec.label))
        .child(div().px(5).py(1).rounded(99).bg(t.raised).text_size(10).text_color(t.dim).child(String(sec.members.length))));

      if (folded) continue;
      for (const a of sec.members) {
        const tab = tabMap.get(a.tab);
        const title = tab ? agentTitle(tab, leads.get(a.tab)) : (a.title || a.program?.name || a.address);
        const since = this.changed[a.address]?.at ?? 0;
        const dur = since ? durationText(now - since) : "";
        const subs = subTree(a.address);
        const subMeta = [a.space_name, dur].filter(Boolean).join(" · ");

        rows.push(h_flex().id(`live-${a.address}`).min_h(38).px(8).py(5).gap(8).rounded(8).items_center().cursor_pointer()
          .bg(a.focused ? t.selected : "#00000000")
          .hover(s => s.bg(a.focused ? t.selected : t.hover))
          .on_click(() => run("pane.focus", { pane: a.pane }))
          .child(programIcon(a.program, 16, t.foreground))
          .child(v_flex().flex_1().min_w(0).gap(1)
            .child(div().min_w(0).truncate().text_size(12.2).when(a.focused, el => el.font_semibold())
              .text_color(a.status === "idle" && !a.focused ? t.muted : t.foreground).child(title))
            .when(Boolean(subMeta), el => el.child(div().min_w(0).truncate().text_size(10.5).text_color(t.dim).child(subMeta))))
          .when(Boolean(statusGlyph(a.status, t)), el => el.child(statusGlyph(a.status, t))));

        for (const k of subs) {
          const st = kidStatus(k);
          const on = k.address === shownAgent;
          rows.push(h_flex().id(`sub-${k.address}`).h(26).pl(26).pr(8).gap(6).rounded(6).items_center().cursor_pointer()
            .when(on, el => el.bg(t.raised)).hover(s => s.bg(t.hover))
            .on_click(() => (listedMap.has(k.address) ? run("pane.focus", { terminal: k.address }) : run("terminal.peek", { terminal: k.address })))
            .child(programIcon(k.program, 13, t.muted))
            .child(div().flex_1().min_w(0).truncate().text_size(11.5).text_color(on ? t.foreground : t.muted).child(k.name || k.program?.name || k.address))
            .when(Boolean(statusGlyph(st, t)), el => el.child(statusGlyph(st, t))));
        }
      }
    }
    return v_flex().w_full().gap(2).children(rows);
  }

  render() {
    const t = theme();
    const p = props() ?? {};
    if (p.mode === "brand") return this.renderBrand(t);
    if (p.mode?.endsWith("-form")) return this.form(p, t);
    if (p.mode) return this.menu(p, t);

    const narrow = isNarrowSidebar();
    const state = model();
    const live = spaces();
    const shown = live.find(space => space.active)?.id;
    if (shown !== this.shown) { this.selected = null; this.shown = shown; }

    const allProjects = projectsWithSpaces(state, live);
    const searchOpen = Boolean(shared(SEARCH_OPEN_KEY));
    if (searchOpen && !this.lastSearchOpen && this.searchInput) {
      this.searchInput.focus();
    }
    this.lastSearchOpen = searchOpen;

    const query = String(shared(SEARCH_QUERY_KEY) ?? "").trim().toLowerCase();
    const viewTab = shared(VIEW_KEY) === "live" ? "live" : "projects";
    const liveAgents = agents();
    const blockedCount = liveAgents.filter(a => a.status === "blocked").length;

    if (narrow) {
      return v_flex().size_full().min_h(0).bg(t.chrome).py(4)
        .child(v_flex().id("cli-project-scroll").flex_1().min_h(0).gap(3).overflow_y_scrollbar().mode("hover").track_scroll(this.scroll)
          .children(allProjects.map(item => this.projectRow(item, 0, true, t))));
    }

    const filteredProjects = query
      ? allProjects.filter(item => item.name.toLowerCase().includes(query) || (item.folder ?? "").toLowerCase().includes(query))
      : allProjects;

    const parents = new Map(state.groups.map(group => [group.id, group.parent]));
    const groupCounts = new Map();
    const activeGroups = new Set();
    for (const project of filteredProjects) {
      const seen = new Set();
      for (let id = project.group; id && !seen.has(id); id = parents.get(id)) {
        seen.add(id);
        groupCounts.set(id, (groupCounts.get(id) ?? 0) + 1);
        if (project.space?.active) activeGroups.add(id);
      }
    }

    const projectRows = [];
    const walkGroup = (parent, depth) => {
      for (const group of state.groups.filter(item => item.parent === parent)) {
        const count = groupCounts.get(group.id) ?? 0;
        if (query && count === 0) continue;
        const folded = query ? false : state.collapsed.includes(group.id);
        projectRows.push(this.groupRow(group, depth, folded, count, activeGroups.has(group.id), t));
        if (!folded) walkGroup(group.id, depth + 1);
      }
      for (const project of filteredProjects.filter(item => item.group === parent)) {
        projectRows.push(this.projectRow(project, depth, false, t));
      }
    };
    walkGroup(null, 0);

    const anyLoading = machines().some(machine => machine.layout === "loading");
    const segBtn = (key, iconName, text, badge) => {
      const on = viewTab === key;
      return h_flex().id(`l2-tab-${key}`).flex_1().h(26).px(6).gap(5).rounded(6).items_center().justify_center().cursor_pointer()
        .border_1().border_color(on ? t.border : "#00000000")
        .bg(on ? t.selected : "#00000000")
        .text_color(on ? t.foreground : t.muted)
        .hover(s => s.bg(on ? t.selected : t.hover).text_color(t.foreground))
        .on_click(() => setShared(VIEW_KEY, key))
        .child(kubaiUi(iconName, 14))
        .child(div().text_size(12).when(on, el => el.font_semibold()).child(text))
        .when(Boolean(badge), el => el.child(badge));
    };

    const liveBadge = blockedCount > 0
      ? div().px(5).py(1).rounded(99).bg(t.blocked + "28").text_size(10).font_semibold().text_color(t.blocked).child(String(blockedCount))
      : liveAgents.length > 0
        ? div().px(5).py(1).rounded(99).bg(t.raised).text_size(10).text_color(t.dim).child(String(liveAgents.length))
        : null;

    return v_flex().size_full().min_h(0).bg(t.chrome).px(8).text_size(13).text_color(t.foreground)
      .when(searchOpen && Boolean(this.searchInput), el => el.child(h_flex().w_full().pb(7).gap(5).items_center().flex_none()
        .child(h_flex().flex_1().min_w(0).h(30).px(8).gap(6).items_center().rounded(7)
          .border_1().border_color(t.border).bg(t.background)
          .child(kubaiUi("search", 13))
          .child(Input.new(this.searchInput).flex_1().min_w(0).text_size(12).text_color(t.foreground))
          .when(Boolean(query), box => box.child(div().id("clear-search").size(18).flex().items_center().justify_center().rounded(4).cursor_pointer()
            .text_color(t.dim).hover(s => s.bg(t.hover).text_color(t.foreground))
            .on_click(() => { this.searchInput.set_value(""); setShared(SEARCH_QUERY_KEY, ""); }).child("×"))))))
      .child(h_flex().w_full().flex_none().p(3).mb(6).gap(3).rounded(8).bg(t.background).border_1().border_color(t.border)
        .child(segBtn("projects", "folder", "项目", null))
        .child(segBtn("live", "bot", "动态", liveBadge)))
      .child(v_flex().id("cli-project-scroll").flex_1().min_h(0).gap(2).pb(10).overflow_y_scrollbar().mode("hover").track_scroll(this.scroll)
        .on_window_mouse_up("left", (_e, cx) => { if (this.drag) cx.timer.after(0, () => { this.drag = null; }); })
        .when(viewTab === "live", el => el.child(this.renderLiveTab(t, Date.now())))
        .when(viewTab === "projects", el => el
          .children(projectRows)
          .when(projectRows.length === 0, box => box.child(v_flex().px(10).py(16).gap(8).items_center()
            .child(div().text_size(12).text_color(t.muted)
              .child(anyLoading ? "正在连接工作区…" : query ? "没有匹配的项目" : "点击右上角 + 添加项目或目录"))
            .when(Boolean(query), btnBox => btnBox.child(
              button("reset-q", "清空搜索", "清空搜索", () => { this.searchInput.set_value(""); setShared(SEARCH_QUERY_KEY, ""); })
                .h(25).px(10).border_color(t.border).bg(t.surface).text_size(11.5)))))));
  }
}
