"""MCP tool call handlers."""

import json
import logging
import uuid
from typing import Any, Dict

from pydantic import ValidationError

from engramvault.db.engine import Database
from engramvault.db.models import RelationRecord
from engramvault.db.repositories.memory_blocks import BlockBudgetExceededError
from engramvault.knowledge.remember import RememberRequest, remember
from engramvault.mcp.schemas import LEGACY_TO_CANONICAL_TOOL
from engramvault.verification import statement_label
from engramvault.knowledge.extractor import guess_category
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp.builders import build_agent_conversation_response, build_agent_search_response


logger = logging.getLogger("engramvault.mcp.handlers")


def handle_mcp_tool_call(
    name: str,
    arguments: Dict[str, Any],
    db: Database,
    planner: QueryPlanner,
    base_url: str = "http://localhost:8080",
    trusted_write: bool = False,
    can_curate: bool = True,
) -> Dict[str, Any]:
    """Executes an MCP tool call in-process against Database & QueryPlanner."""
    canonical = LEGACY_TO_CANONICAL_TOOL.get(name, name)
    if name in LEGACY_TO_CANONICAL_TOOL:
        logger.warning("Deprecated MCP tool '%s' called; migrate to '%s'", name, canonical)

    try:
        if canonical == "engramvault_search":
            res = build_agent_search_response(
                db=db,
                planner=planner,
                query=str(arguments.get("query", "")).strip(),
                limit=int(arguments.get("limit", 10)),
                category=arguments.get("category"),
                provider=arguments.get("provider"),
                base_url=base_url,
            )
            return {"content": [{"type": "text", "text": res["markdown_brief"]}], "structuredContent": res}

        if canonical == "engramvault_get_conversation":
            conv_id = str(arguments.get("conversation_id", "")).strip()
            res = build_agent_conversation_response(
                db=db,
                conv_id=conv_id,
                max_messages=int(arguments.get("max_messages", 40)),
                base_url=base_url,
            )
            if not res:
                return {"isError": True, "content": [{"type": "text", "text": f"Conversazione `{conv_id}` non trovata nel Vault."}]}
            return {"content": [{"type": "text", "text": res["markdown_transcript"]}], "structuredContent": res}

        if canonical == "engramvault_ask":
            res = planner.route_query(str(arguments.get("query", "")).strip(), mode=str(arguments.get("mode", "auto")))
            answer_md = res.get("answer") or json.dumps(res, ensure_ascii=False, indent=2)
            return {"content": [{"type": "text", "text": answer_md}], "structuredContent": res}

        if canonical == "engramvault_get_context":
            ctx = db.build_agent_context(
                query=arguments.get("query") or arguments.get("q"),
                categories=arguments.get("categories") or arguments.get("category"),
                max_facts=int(arguments.get("max_facts", 50)),
                max_decisions=int(arguments.get("max_decisions", 20)),
                blocks=arguments.get("blocks"),
            )
            return {"content": [{"type": "text", "text": ctx["context_markdown"]}], "structuredContent": ctx}

        if canonical == "engramvault_remember_fact":
            return _handle_remember(arguments, db, "fact", trusted_write)

        if canonical == "engramvault_remember_decision":
            return _handle_remember(arguments, db, "decision", trusted_write)

        if canonical == "engramvault_get_entity_graph":
            return _handle_get_entity_graph(arguments, db)

        if canonical == "engramvault_remember_relation":
            return _handle_remember_relation(arguments, db, trusted_write)

        if canonical == "engramvault_forget_fact":
            return _handle_forget_fact(arguments, db, can_curate=can_curate)

        if canonical == "engramvault_get_blocks":
            return _handle_get_blocks(arguments, db)

        if canonical == "engramvault_update_block":
            return _handle_update_block(arguments, db, can_curate=can_curate)

        return {"isError": True, "content": [{"type": "text", "text": f"Tool MCP sconosciuto: `{name}`"}]}
    except ValidationError:
        return {"isError": True, "content": [{"type": "text", "text": "Invalid tool arguments"}]}
    except BlockBudgetExceededError as exc:
        return {
            "isError": True,
            "content": [{"type": "text", "text": str(exc)}],
            "structuredContent": {
                "error": "budget_exceeded",
                "used_chars": exc.used_chars,
                "max_chars": exc.max_chars,
            },
        }
    except (ValueError, LookupError, PermissionError) as exc:
        return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
    except Exception:
        logger.exception("MCP tool execution failed")
        return {"isError": True, "content": [{"type": "text", "text": "Tool execution failed; consult server logs"}]}


def _handle_remember(arguments: Dict[str, Any], db: Database, kind: str, trusted: bool) -> Dict[str, Any]:
    payload = RememberRequest.model_validate({**arguments, "record_type": kind})
    result = remember(db, payload, trusted=trusted)
    title = "Decisione" if kind == "decision" else "Fatto"
    state = result["verification_status"]
    message = (f"{title} già presente (deduplicata/o)" if result["deduplicated"] else f"{title} registrato/a")
    if kind == "decision" and not result["deduplicated"]:
        message = "Decisione registrata"
    message += f" in EngramVault (`id`: `{result['id']}`, verification: `{state}`)."
    return {"content": [{"type": "text", "text": message}], "structuredContent": result}


def _handle_get_entity_graph(arguments: Dict[str, Any], db: Database) -> Dict[str, Any]:
    entity = str(arguments.get("entity", "")).strip()
    depth = int(arguments.get("depth", 1))
    graph_data = db.get_entity_graph(entity, depth=depth)
    root = graph_data.get("root")
    if not root:
        return {"isError": True, "content": [{"type": "text", "text": f"Entità `{entity}` non trovata nel Knowledge Graph."}]}

    md_lines = [
        f"## 🕸️ Knowledge Graph: `{root['name']}` (`{root.get('category', 'general')}`)",
        f"- **Profondità esplorata**: {graph_data['depth']} salto/i",
        f"- **Nodi connessi**: {len(graph_data['nodes'])}",
        f"- **Archi/Relazioni**: {len(graph_data['edges'])}",
        "",
        "### Relazioni Semantiche & Connessioni:",
    ]
    if graph_data["edges"]:
        for e in graph_data["edges"]:
            md_lines.append(
                f"- **{e['from_name']}** (`{e['from_category']}`) $\\xrightarrow{{\\text{{{e['relation_type']}}}}}$ **{e['to_name']}** (`{e['to_category']}`)"
            )
    else:
        md_lines.append("- _Nessuna relazione esplicita registrata per questa entità._")
    md_lines.append("")

    if graph_data["statements"]:
        md_lines.append(f"### Fatti & Claims sui nodi del grafo ({len(graph_data['statements'])}):")
        for s in graph_data["statements"][:15]:
            md_lines.append(f"- **[{statement_label(s)}] {s['subject']}** $\\rightarrow$ `{s['predicate']}`: **{s['object']}**")
        md_lines.append("")

    return {"content": [{"type": "text", "text": "\n".join(md_lines)}], "structuredContent": graph_data}


def _handle_remember_relation(arguments: Dict[str, Any], db: Database, trusted: bool = False) -> Dict[str, Any]:
    from_ent = str(arguments.get("from_entity", "")).strip()
    to_ent = str(arguments.get("to_entity", "")).strip()
    rel_type = str(arguments.get("relation_type", "relates_to")).strip()
    if not from_ent or not to_ent:
        return {"isError": True, "content": [{"type": "text", "text": "from_entity e to_entity sono obbligatori."}]}

    f_cat = guess_category(from_ent, db=db)
    t_cat = guess_category(to_ent, db=db)
    f_id = db.upsert_entity(from_ent, f_cat)
    t_id = db.upsert_entity(to_ent, t_cat)
    state = "AUTHORIZED_AGENT" if trusted else "PENDING"
    rel_id = db.insert_relation(
        RelationRecord(id=str(uuid.uuid4()), from_entity_id=f_id, to_entity_id=t_id, relation_type=rel_type),
        verification_status=state,
        author="agent",
    )
    return {
        "content": [
            {
                "type": "text",
                "text": f"Relazione registrata in EngramVault (`id`: `{rel_id}`, verification: `{state}`): **{from_ent}** (`{f_cat}`) -> `{rel_type}` -> **{to_ent}** (`{t_cat}`).",
            }
        ],
        "structuredContent": {
            "status": "success",
            "id": rel_id,
            "from_entity": from_ent,
            "relation_type": rel_type,
            "to_entity": to_ent,
            "verification_status": state,
        },
    }


def _handle_forget_fact(
    arguments: Dict[str, Any],
    db: Database,
    can_curate: bool = True,
) -> Dict[str, Any]:
    res = db.forget_statement(
        statement_id=arguments.get("statement_id") or arguments.get("id"),
        subject=arguments.get("subject"),
        predicate=arguments.get("predicate"),
        object_value=arguments.get("object_value") or arguments.get("object"),
        reason=arguments.get("reason"),
        allow_trusted_invalidation=can_curate,
        reviewer="authorized_agent" if can_curate else "agent",
    )
    if res["status"] == "not_found":
        return {"isError": True, "content": [{"type": "text", "text": res["message"]}], "structuredContent": res}
    if res["status"] == "ambiguous":
        lines = [res["message"], ""]
        for c in res["candidates"]:
            lines.append(f"- `{c['id']}`: **{c['subject']}** `{c['predicate']}` = `{c['object']}`")
        return {"isError": True, "content": [{"type": "text", "text": "\n".join(lines)}], "structuredContent": res}
    return {
        "content": [
            {
                "type": "text",
                "text": f"Statement invalidato (`id`: `{res['id']}`, `valid_until`: `{res['valid_until']}`): **{res['subject']}** `{res['predicate']}` = `{res['object']}`.",
            }
        ],
        "structuredContent": res,
    }


def _handle_get_blocks(arguments: Dict[str, Any], db: Database) -> Dict[str, Any]:
    label = (arguments.get("label") or "").strip()
    include_inactive = bool(arguments.get("include_inactive", False))
    if label:
        block = db.get_memory_block(label)
        if not block:
            return {"isError": True, "content": [{"type": "text", "text": f"Core Memory Block `{label}` non trovato."}]}
        md = (
            f"### `{block['label']}` — {block['title']} ({block['used_chars']}/{block['max_chars']} chars, "
            f"active={block['is_active']})\n\n{block['content']}"
        )
        return {"content": [{"type": "text", "text": md}], "structuredContent": block}

    blocks = db.list_memory_blocks(include_inactive=include_inactive)
    if not blocks:
        return {
            "content": [{"type": "text", "text": "_Nessun Core Memory Block registrato._"}],
            "structuredContent": {"blocks": []},
        }
    lines = [f"## 🧠 Core Memory Blocks ({len(blocks)})", ""]
    for b in blocks:
        cat = b.get("category") or "global"
        st = "active" if b["is_active"] else "inactive"
        lines.append(
            f"- **`{b['label']}`** ({b['title']}) — `{b['used_chars']}/{b['max_chars']}` chars · `{cat}` · `{st}`"
        )
    return {"content": [{"type": "text", "text": "\n".join(lines)}], "structuredContent": {"blocks": blocks}}


def _handle_update_block(
    arguments: Dict[str, Any],
    db: Database,
    can_curate: bool = True,
) -> Dict[str, Any]:
    if not can_curate:
        raise PermissionError("Core Memory Block updates require memory:curate scope")
    label = str(arguments.get("label", "")).strip()
    if not label:
        return {"isError": True, "content": [{"type": "text", "text": "label è obbligatorio."}]}
    content = arguments.get("content")
    if content is None:
        return {"isError": True, "content": [{"type": "text", "text": "content è obbligatorio."}]}
    operation = str(arguments.get("operation", "replace")).strip().lower()
    title = arguments.get("title")
    updated = db.update_memory_block(
        label=label,
        content=str(content),
        title=str(title) if title is not None else None,
        operation=operation,
    )
    msg = (
        f"Core Memory Block `{updated['label']}` aggiornato ({operation}): "
        f"`{updated['used_chars']}/{updated['max_chars']}` chars (`{updated['remaining_chars']}` residui)."
    )
    return {"content": [{"type": "text", "text": msg}], "structuredContent": updated}
