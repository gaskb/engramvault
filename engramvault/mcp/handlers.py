"""MCP tool call handlers."""

import json
import time
import uuid
from typing import Any, Dict

from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, RelationRecord, StatementRecord
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.dedup import find_duplicate_decision, find_duplicate_statement
from engramvault.knowledge.extractor import guess_category
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp.builders import build_agent_conversation_response, build_agent_search_response


def handle_mcp_tool_call(
    name: str,
    arguments: Dict[str, Any],
    db: Database,
    planner: QueryPlanner,
    base_url: str = "http://localhost:8080",
) -> Dict[str, Any]:
    """Executes an MCP tool call in-process against Database & QueryPlanner."""
    try:
        if name == "memoria_search":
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

        if name == "memoria_get_conversation":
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

        if name == "memoria_ask":
            res = planner.route_query(str(arguments.get("query", "")).strip(), mode=str(arguments.get("mode", "auto")))
            answer_md = res.get("answer") or json.dumps(res, ensure_ascii=False, indent=2)
            return {"content": [{"type": "text", "text": answer_md}], "structuredContent": res}

        if name == "memoria_get_context":
            ctx = db.build_agent_context(
                query=arguments.get("query") or arguments.get("q"),
                categories=arguments.get("categories") or arguments.get("category"),
                max_facts=int(arguments.get("max_facts", 50)),
                max_decisions=int(arguments.get("max_decisions", 20)),
            )
            return {"content": [{"type": "text", "text": ctx["context_markdown"]}], "structuredContent": ctx}

        if name == "memoria_remember_fact":
            return _handle_remember_fact(arguments, db)

        if name == "memoria_remember_decision":
            return _handle_remember_decision(arguments, db)

        if name == "memoria_get_entity_graph":
            return _handle_get_entity_graph(arguments, db)

        if name == "memoria_remember_relation":
            return _handle_remember_relation(arguments, db)

        return {"isError": True, "content": [{"type": "text", "text": f"Tool MCP sconosciuto: `{name}`"}]}
    except Exception as exc:
        return {"isError": True, "content": [{"type": "text", "text": f"Errore durante l'esecuzione di `{name}`: {exc}"}]}


def _handle_remember_fact(arguments: Dict[str, Any], db: Database) -> Dict[str, Any]:
    subject = str(arguments.get("subject", "")).strip()
    predicate = str(arguments.get("predicate", "owned_by_user")).strip()
    object_value = str(arguments.get("object_value", "")).strip()
    category = arguments.get("category") or guess_category(subject)
    notes = arguments.get("notes") or "Registrato da Agente AI via MCP"

    dup = find_duplicate_statement(db=db, subject=subject, predicate=predicate, object_value=object_value, statement_type="FACT")
    if dup["is_duplicate"]:
        existing_id = dup["existing_id"]
        msg = (
            f"ℹ️ Fatto già presente in EngramVault (deduplicato, `id`: `{existing_id}`, "
            f"similarità `{dup['similarity']}`): **{subject}** -> `{predicate}`: **{object_value}**"
        )
        return {
            "content": [{"type": "text", "text": msg}],
            "structuredContent": {
                "id": existing_id,
                "deduplicated": True,
                "dedup_status": "deduplicated",
                "similarity": dup["similarity"],
            },
        }

    ent_id = db.upsert_entity(subject, category)
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    conflict = detect_contradiction(
        db=db, subject=subject, predicate=predicate, object_value=object_value, statement_type="FACT", entity_category=category
    )
    conflict_json = json.dumps(conflict, ensure_ascii=False) if conflict.get("has_conflict") else None
    supersedes_id = conflict.get("conflicting_id") if conflict.get("conflict_type") == "SUPERSEDES" else None
    if supersedes_id:
        db.invalidate_statement(supersedes_id, valid_until=now_iso)

    stmt = StatementRecord(
        id=str(uuid.uuid4()),
        entity_id=ent_id,
        statement_type="FACT",
        subject=subject,
        predicate=predicate,
        object=object_value,
        author="agent",
        confidence=1.0,
        valid_from=now_iso,
        is_current=1,
        supersedes_id=supersedes_id,
        notes=notes,
        conflict_json=conflict_json,
    )
    stmt_id = db.insert_statement(stmt)
    msg = f"✅ Fatto registrato in EngramVault (`id`: `{stmt_id}`): **{subject}** (`{category}`) -> `{predicate}`: **{object_value}**"
    if conflict.get("has_conflict"):
        msg += f"\n\n⚠️ **Nota Rilevamento Contraddizione ({conflict['conflict_type']})**: {conflict['explanation']}"
    return {"content": [{"type": "text", "text": msg}], "structuredContent": {"id": stmt_id, "conflict": conflict}}


def _handle_remember_decision(arguments: Dict[str, Any], db: Database) -> Dict[str, Any]:
    topic = str(arguments.get("topic", "")).strip()
    decision_text = str(arguments.get("decision_text", "")).strip()
    status = str(arguments.get("status", "ADOPTED")).upper()

    dup = find_duplicate_decision(db=db, topic=topic, decision_text=decision_text, status=status)
    if dup["is_duplicate"]:
        existing_id = dup["existing_id"]
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"ℹ️ Decisione già presente in EngramVault (deduplicata, `id`: `{existing_id}`, "
                        f"similarità `{dup['similarity']}`): **[{status}] {topic}** — {decision_text}"
                    ),
                }
            ],
            "structuredContent": {
                "id": existing_id,
                "deduplicated": True,
                "dedup_status": "deduplicated",
                "similarity": dup["similarity"],
            },
        }

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    dec = DecisionRecord(id=str(uuid.uuid4()), topic=topic, decision_text=decision_text, status=status, decided_at=now_iso)
    dec_id = db.insert_decision(dec)
    return {
        "content": [{"type": "text", "text": f"✅ Decisione registrata in EngramVault (`id`: `{dec_id}`): **[{status}] {topic}** — {decision_text}"}]
    }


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
            md_lines.append(f"- **[{s['statement_type']}] {s['subject']}** $\\rightarrow$ `{s['predicate']}`: **{s['object']}**")
        md_lines.append("")

    return {"content": [{"type": "text", "text": "\n".join(md_lines)}], "structuredContent": graph_data}


def _handle_remember_relation(arguments: Dict[str, Any], db: Database) -> Dict[str, Any]:
    from_ent = str(arguments.get("from_entity", "")).strip()
    to_ent = str(arguments.get("to_entity", "")).strip()
    rel_type = str(arguments.get("relation_type", "relates_to")).strip()
    if not from_ent or not to_ent:
        return {"isError": True, "content": [{"type": "text", "text": "from_entity e to_entity sono obbligatori."}]}

    f_cat = guess_category(from_ent)
    t_cat = guess_category(to_ent)
    f_id = db.upsert_entity(from_ent, f_cat)
    t_id = db.upsert_entity(to_ent, t_cat)
    rel_id = db.insert_relation(
        RelationRecord(id=str(uuid.uuid4()), from_entity_id=f_id, to_entity_id=t_id, relation_type=rel_type)
    )
    return {
        "content": [
            {
                "type": "text",
                "text": f"✅ Relazione registrata in EngramVault (`id`: `{rel_id}`): **{from_ent}** (`{f_cat}`) $\\xrightarrow{{\\text{{{rel_type}}}}}$ **{to_ent}** (`{t_cat}`)",
            }
        ]
    }
