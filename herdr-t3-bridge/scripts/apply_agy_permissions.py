#!/usr/bin/env python3
"""Update ~/.gemini/antigravity-cli/settings.json with Scheme A allowlist & high-risk ask guards."""
from __future__ import annotations

import json
from pathlib import Path

ADD_ALLOW = [
    "mcp(agy-fast_fast/batch_search)",
    "mcp(agy-fast_fast/quick_outline)",
    "mcp(agy-fast_fast/read_slices)",
    "mcp(agy-fast_fast/apply_edits)",
    "mcp(agy-fast_fast/run_checks)",
    "command(git)",
    "command(python3)",
    "command(python)",
    "command(pytest)",
    "command(pip)",
    "command(uv)",
    "command(node)",
    "command(npm)",
    "command(npx)",
    "command(pnpm)",
    "command(yarn)",
    "command(mvn)",
    "command(gradle)",
    "command(go)",
    "command(cargo)",
    "command(ls)",
    "command(cat)",
    "command(head)",
    "command(tail)",
    "command(find)",
    "command(rg)",
    "command(grep)",
    "command(wc)",
    "command(ps)",
    "command(which)",
    "command(curl)",
    "command(hc)",
    "command(t3)",
    "command(herdr-t3-sync)",
    "command(systemctl)",
    "command(journalctl)",
]

ADD_ASK = [
    "command(rm -rf *)",
    "command(rm -r *)",
    "command(sudo *)",
    "command(git push --force*)",
    "command(git push -f *)",
    "command(git reset --hard*)",
    "command(git clean -fd*)",
    "command(git clean -f*)",
    "command(chmod -R 777*)",
    "command(dd *)",
    "command(mkfs*)",
    "command(shutdown*)",
    "command(reboot*)",
    "command(kill -9 *)",
    "command(pkill *)",
]


def main() -> None:
    p = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    perms = data.setdefault("permissions", {})

    allow = list(perms.get("allow") or [])
    for rule in ADD_ALLOW:
        if rule not in allow:
            allow.append(rule)
    perms["allow"] = allow

    ask = list(perms.get("ask") or [])
    for rule in ADD_ASK:
        if rule not in ask:
            ask.append(rule)
    perms["ask"] = ask

    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已更新 {p}（allow: {len(allow)} 条, ask: {len(ask)} 条）")


if __name__ == "__main__":
    main()
