"""一次性验收脚本（任务 #83）：不起 worker、不调模型，把 9 个 dsh agent 的
装配资产清单离线 dump 出来——每个 agent 的：
  - prompt 文件路径与大小
  - skills 目录（逐项列出真实 SKILL 名）
  - biz MCP URL + server name
  - 附加 extra_mcp_servers
  - memory workspace root + label
  - playwright_mcp 开关
  - enable_tool_guards / max_model_steps / repeat_thresholds
  - cli_apps 默认开关

产物会写到 .workbuddy/memory/2026-11-13-agent-assets-audit.md。

不起 :2026 worker、不调 LLM、不要求任何 MCP 服务在线；纯粹从代码与文件
系统读取拼装结果。这就是 dsh 侧每个 agent 拿得到的"静态能力面"——也就是
任务 #83 在不动现有流量红线下能做的最强验收。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# 为了让 deeptutor 包能 import,得保证 cwd = repo root
import os
os.chdir(REPO)


def _list_skills(directories):
    out: list[str] = []
    for d in directories or []:
        if not d.exists():
            continue
        for entry in sorted(d.iterdir()):
            if entry.is_dir() and (entry / "SKILL.md").is_file():
                out.append(entry.name)
            elif entry.is_file() and entry.suffix == ".md" and entry.name != "SKILL.md":
                out.append(entry.stem)
    return out


def dump(slug: str) -> dict:
    # 延迟到函数内 import,避免 deeptutor/__init__ 副作用在脚本顶层拉起
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import get_assets

    try:
        assets = get_assets(slug)
    except Exception as exc:  # noqa: BLE001
        return {"slug": slug, "error": f"assets 装载失败: {exc}"}

    prompt_path = Path(assets.prompt_base_file) if assets.prompt_base_file else None
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic

    prompt_source = (
        f"live deeptutor.testlab_backend.agents.{dsh_driver_generic._ORIGINAL_MODULES[slug]}.agent.SYSTEM_PROMPT"
        if assets.prompt_loader is not None and slug in dsh_driver_generic._ORIGINAL_MODULES
        else "static file"
    )
    prompt_stat = None
    if prompt_path and prompt_path.exists():
        prompt_stat = {
            "path": str(prompt_path),
            "size_bytes": prompt_path.stat().st_size,
        }
    elif prompt_path:
        prompt_stat = {"path": str(prompt_path), "missing": True}

    skills = []
    for d in assets.skills_dirs or []:
        skills.append(
            {
                "dir": str(d),
                "exists": d.exists(),
                "skills": _list_skills([d]),
            }
        )

    mem_ws = None
    if assets.memory_ws_root is not None:
        mem_root = Path(assets.memory_ws_root)
        mem_ws = {
            "path": str(mem_root),
            "exists": mem_root.exists(),
            "label": assets.memory_label,
            "agents_md": (mem_root / "memories" / "AGENTS.md").exists(),
        }

    return {
        "slug": slug,
        "prompt": prompt_stat,
        "prompt_source": prompt_source,
        "inherit_mcp_bindings": assets.inherit_mcp_bindings,
        "shared_cli_apps": assets.shared_cli_apps,
        "skills": skills,
        "biz_mcp_url": assets.biz_mcp_url,
        "biz_mcp_server_name": assets.biz_mcp_server_name,
        "extra_mcp_servers": assets.extra_mcp_servers or [],
        "enable_playwright_mcp": assets.enable_playwright_mcp,
        "enable_tool_guards": assets.enable_tool_guards,
        "max_model_steps": assets.max_model_steps,
        "repeat_thresholds": assets.repeat_thresholds,
        "memory": mem_ws,
    }


async def main() -> None:
    slugs = [
        "web_agent",
        "api_agent",
        "perf_agent",
        "security_agent",
        "android_agent",
        "testcase_generator_agent",
        "scheduler_agent",
        "infra_agent",
        "chat_agent",
    ]
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "purpose": "#83 逐 agent 真实 dsh 资产验收（离线静态层面）",
        "results": [],
    }
    for slug in slugs:
        try:
            row = dump(slug)
        except Exception as exc:  # noqa: BLE001
            row = {"slug": slug, "error": f"unhandled: {exc}"}
        out["results"].append(row)

    # 同时输出 JSON 与一份 Markdown 给人看
    json_path = REPO / "data" / "audit_agent_assets.json"
    json_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    md_path = REPO / ".workbuddy" / "memory" / "2026-11-13-agent-assets-audit.md"
    md_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 9 个 dsh agent 装配资产离线验收（任务 #83 静态层面）",
             "",
             f"生成时间: {out['generated_at']}",
             "途径: `python scripts/audit_agent_assets.py` (不起 worker,不调模型；动态原提示词源+静态装配)", 
             ""]
    for r in out["results"]:
        lines.append(f"## `{r['slug']}`")
        if "error" in r:
            lines.append(f"- ⚠️ {r['error']}")
            continue
        prompt = r["prompt"] or {}
        lines.append(f"- prompt source: `{r['prompt_source']}`")
        if prompt.get("missing"):
            lines.append(f"- prompt: ❌ 缺 `{prompt['path']}`")
        elif prompt:
            lines.append(f"- prompt file: `{prompt['path']}` ({prompt['size_bytes']} bytes)")
        if r["skills"]:
            for s in r["skills"]:
                status = "ok" if s["exists"] else "missing"
                lines.append(f"- skills `{s['dir']}` [{status}] → {len(s['skills'])} 项")
                for sk in s["skills"][:24]:
                    lines.append(f"  - {sk}")
                if len(s["skills"]) > 24:
                    lines.append(f"  - …({len(s['skills']) - 24} 条省略)")
        else:
            lines.append("- skills: (无)")
        lines.append(f"- biz MCP: `{r['biz_mcp_url']}` (server=`{r['biz_mcp_server_name']}`)")
        if r["extra_mcp_servers"]:
            for m in r["extra_mcp_servers"]:
                lines.append(f"- extra MCP: {m}")
        lines.append(f"- playwright_mcp enabled: {r['enable_playwright_mcp']}")
        lines.append(f"- tool guards enabled: {r['enable_tool_guards']}"
                     + (f" (max_model_steps={r['max_model_steps']}, repeat={r['repeat_thresholds']})"
                        if r["enable_tool_guards"] else ""))
        mem = r["memory"]
        if mem:
            exists = "ok" if mem["exists"] else "missing"
            agents_md = "ok" if mem["agents_md"] else "缺"
            lines.append(f"- memory `{mem['path']}` [{exists}] label=`{mem['label']}` AGENTS.md=[{agents_md}]")
        else:
            lines.append("- memory: (无)")
        lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"OK json={json_path}")
    print(f"OK md  ={md_path}")


if __name__ == "__main__":
    asyncio.run(main())
