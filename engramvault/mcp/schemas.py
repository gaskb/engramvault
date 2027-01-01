"""MCP Server metadata, instructions, and JSON Schema tool definitions (#37, #66)."""

from typing import Any, Dict, List

from engramvault.config import API_VERSION

MCP_SERVER_INFO = {
    "name": "engramvault-mcp",
    "version": API_VERSION,
}

MCP_INSTRUCTIONS = (
    "EngramVault è il Vault Storico delle conversazioni (ChatGPT, Claude, Gemini, Ollama, Antigravity), "
    "dei Core Memory Blocks, dei Fatti Verificati (inventario hardware/software, configurazioni, preferenze) "
    "e delle Decisioni Architetturali dell'utente.\n"
    "Usa `engramvault_get_context` come prima chiamata ad avvio sessione (o per il comando /context) per ottenere il profilo utente consolidato e i Core Memory Blocks in < 50ms.\n"
    "Usa `engramvault_search` per cercare rapidamente discussioni passate, fatti o decisioni su un argomento.\n"
    "Usa `engramvault_get_conversation` per leggere i messaggi completi di una conversazione trovata.\n"
    "Usa `engramvault_remember_fact`, `engramvault_remember_decision` o `engramvault_update_block` per salvare nuove conoscenze emerse durante la sessione.\n"
    "Nota: i tool con prefisso `memoria_*` restano disponibili come alias deprecati per retrocompatibilità."
)

_CANONICAL_MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "engramvault_get_context",
        "description": (
            "Recupera in tempi ultra-rapidi (< 50ms) i Core Memory Blocks attivi, il Profilo Utente consolidato "
            "e il contesto attivo (fatti verificati attivi, configurazioni, hardware posseduto e decisioni architetturali). "
            "Supporta filtraggio per categorie (es. 'homelab_infra', 'software', 'hardware_pc'), blocchi ('blocks') e query "
            "per limitare il contesto a quanto pertinente alla sessione di lavoro."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Filtro semantico o tema della sessione (es. 'docker deployment', 'fastapi', 'proxmox'). Se fornito, seleziona solo i fatti e decisioni pertinenti.",
                },
                "categories": {
                    "type": "string",
                    "description": "Filtro opzionale per categoria/e separate da virgola (es. 'homelab_infra', 'software,hardware_pc').",
                },
                "blocks": {
                    "type": "string",
                    "description": "Filtro opzionale per label di Core Memory Blocks separati da virgola (es. 'homelab_topology,coding_standards').",
                },
                "max_facts": {
                    "type": "integer",
                    "description": "Numero massimo di fatti attivi da includere nel sommario (default: 50).",
                    "default": 50,
                },
                "max_decisions": {
                    "type": "integer",
                    "description": "Numero massimo di decisioni attive da includere nel sommario (default: 20).",
                    "default": 20,
                },
            },
        },
    },
    {
        "name": "engramvault_search",
        "description": (
            "Ricerca ibrida ultra-veloce (< 30ms) nel Vault di EngramVault (Fatti verificati, Claims, Decisioni storiche "
            "e chunk di conversazioni passate su ChatGPT, Claude, Gemini, Ollama e Antigravity). "
            "Restituisce sia un riassunto Markdown pronto per l'agente sia i dati strutturati con conversation_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Termini di ricerca o domanda (es. 'proxmox backup', 'docker buildx', 'fastapi sqlite', 'wireguard vpn').",
                },
                "limit": {
                    "type": "integer",
                    "description": "Numero massimo di risultati per sezione (default: 10).",
                    "default": 10,
                },
                "category": {
                    "type": "string",
                    "description": "Filtro opzionale per categoria entità (es. 'homelab_infra', 'software', 'hardware_pc', 'project').",
                },
                "provider": {
                    "type": "string",
                    "description": "Filtro opzionale per sorgente chat ('chatgpt', 'claude', 'claude-code', 'gemini', 'ollama', 'antigravity').",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "engramvault_get_conversation",
        "description": (
            "Recupera i dettagli completi, i fatti/decisioni estratti e la trascrizione dei messaggi di una specifica "
            "conversazione passata tramite il suo `conversation_id`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "description": "UUID della conversazione nel Vault di EngramVault.",
                },
                "max_messages": {
                    "type": "integer",
                    "description": "Numero massimo di messaggi da restituire (default: 40).",
                    "default": 40,
                },
            },
            "required": ["conversation_id"],
        },
    },
    {
        "name": "engramvault_ask",
        "description": (
            "Interroga il motore di sintesi LLM di EngramVault per ottenere una risposta ragionata multi-hop "
            "combinando l'inventario utente (FACT), i claims tecnici e le fonti storiche."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Domanda completa in linguaggio naturale.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["auto", "synthetic", "structured", "extractive"],
                    "description": "Modalità di esecuzione ('auto' consigliata).",
                    "default": "auto",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "engramvault_remember_fact",
        "description": (
            "Propone un nuovo fatto (FACT) o preferenza, in attesa di verifica salvo autorizzazione esplicita, nel Knowledge Layer di EngramVault "
            "(es. possesso di un componente hardware/software, configurazione scelta, preferenza tecnica)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": {
                    "type": "string",
                    "description": "Soggetto o entità (es. 'ThinkPad T14', 'Proxmox VM 103', 'EngramVault').",
                },
                "predicate": {
                    "type": "string",
                    "description": "Predicato/relazione (es. 'owned_by_user', 'configured_with', 'installed_on', 'prefers').",
                    "default": "owned_by_user",
                },
                "object_value": {
                    "type": "string",
                    "description": "Valore o stato dell'oggetto (es. 'true', 'localhost:5006', 'SQLite').",
                },
                "category": {
                    "type": "string",
                    "description": "Categoria dell'entità (es. 'homelab_infra', 'software', 'hardware_pc', 'project').",
                },
                "notes": {
                    "type": "string",
                    "description": "Contesto o note aggiuntive sull'origine del fatto.",
                },
            },
            "required": ["subject", "predicate", "object_value"],
        },
    },
    {
        "name": "engramvault_remember_decision",
        "description": (
            "Propone una Decisione Architetturale o Tecnica da verificare nel registro decisionale di EngramVault."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": "Ambito o tema della decisione (es. 'Standard UI Homelab', 'HTTPS Servizi Interni').",
                },
                "decision_text": {
                    "type": "string",
                    "description": "Descrizione della decisione presa, incluse le motivazioni e le alternative scartate.",
                },
                "status": {
                    "type": "string",
                    "enum": ["ADOPTED", "EVALUATING", "SUPERSEDED", "ABANDONED"],
                    "default": "ADOPTED",
                },
            },
            "required": ["topic", "decision_text"],
        },
    },
    {
        "name": "engramvault_get_entity_graph",
        "description": (
            "Esplora il grafo di conoscenza (Knowledge Graph) intorno a un'entità fino a una profondità indicata (1 o 2 salti), "
            "restituendo le relazioni semantiche/fisiche connesse (es. 'connected_to', 'runs_on', 'part_of', 'depends_on', 'uses'), "
            "i nodi adiacenti e i fatti/claim associati a ciascun nodo."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {
                    "type": "string",
                    "description": "Nome dell'entità o UUID da esplorare nel grafo (es. 'EngramVault', 'Docker', 'Proxmox').",
                },
                "depth": {
                    "type": "integer",
                    "description": "Profondità di attraversamento del grafo (default: 1, max: 2).",
                    "default": 1,
                },
            },
            "required": ["entity"],
        },
    },
    {
        "name": "engramvault_remember_relation",
        "description": (
            "Collega semanticamente due entità nel Knowledge Graph creando una relazione diretta "
            "(es. 'EngramVault' runs_on 'Docker', 'Shure SM58' connected_to 'Audient iD24')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_entity": {"type": "string", "description": "Nome dell'entità sorgente."},
                "relation_type": {
                    "type": "string",
                    "description": "Tipo di relazione (es. 'connected_to', 'runs_on', 'depends_on', 'part_of', 'compatible_with', 'subproject_of', 'uses', 'created_by').",
                },
                "to_entity": {"type": "string", "description": "Nome dell'entità destinazione."},
            },
            "required": ["from_entity", "relation_type", "to_entity"],
        },
    },
    {
        "name": "engramvault_forget_fact",
        "description": (
            "Invalida in modo non distruttivo (SCD Type 2: is_current=0, valid_until=now) un fatto o una relazione "
            "del Knowledge Graph non più attuali (es. hardware venduto, servizio dismesso, cavo spostato). "
            "Identifica il record tramite `statement_id` oppure `(subject, predicate)` con `object_value` opzionale."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "statement_id": {
                    "type": "string",
                    "description": "UUID dello statement/relazione da invalidare (opzionale se si forniscono subject e predicate).",
                },
                "subject": {
                    "type": "string",
                    "description": "Soggetto dello statement (es. 'Audient iD22', 'EngramVault').",
                },
                "predicate": {
                    "type": "string",
                    "description": "Predicato o tipo di relazione (es. 'owned_by_user', 'runs_on', 'connected_to').",
                },
                "object_value": {
                    "type": "string",
                    "description": "Valore oggetto opzionale per disambiguare match multipli.",
                },
                "reason": {
                    "type": "string",
                    "description": "Motivazione opzionale aggiunta alle note (es. 'Venduto', 'Migrato su VM 105').",
                },
            },
        },
    },
    {
        "name": "engramvault_get_blocks",
        "description": (
            "Legge l'elenco dei Core Memory Blocks o un singolo blocco per `label`, inclusi `used_chars` e `max_chars` residui. "
            "Utile prima di eseguire un `engramvault_update_block`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "label": {
                    "type": "string",
                    "description": "Label opzionale di un singolo blocco (es. 'homelab_topology'). Se omessa, elenca i blocchi.",
                },
                "include_inactive": {
                    "type": "boolean",
                    "description": "Include anche i blocchi disattivati (default: false).",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "engramvault_update_block",
        "description": (
            "Aggiorna il contenuto di un Core Memory Block esistente (`replace` o `append`) rispettando il budget `max_chars`. "
            "Restituisce errore esplicito con caratteri usati/disponibili se il budget viene superato."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "label": {
                    "type": "string",
                    "description": "Label del blocco da aggiornare (es. 'homelab_topology', 'coding_standards').",
                },
                "content": {
                    "type": "string",
                    "description": "Nuovo testo da sostituire (`replace`) o accodare (`append`).",
                },
                "operation": {
                    "type": "string",
                    "enum": ["replace", "append"],
                    "description": "Modalità di aggiornamento: 'replace' (default) o 'append'.",
                    "default": "replace",
                },
                "title": {
                    "type": "string",
                    "description": "Titolo opzionale aggiornato del blocco.",
                },
            },
            "required": ["label", "content"],
        },
    },
]


def _build_legacy_aliases(canonical_tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    aliases: List[Dict[str, Any]] = []
    for tool in canonical_tools:
        canonical_name = tool["name"]
        legacy_name = canonical_name.replace("engramvault_", "memoria_", 1)
        aliases.append(
            {
                "name": legacy_name,
                "description": f"[DEPRECATED: use `{canonical_name}` instead] {tool['description']}",
                "inputSchema": tool["inputSchema"],
            }
        )
    return aliases


CANONICAL_TOOL_NAMES = frozenset(t["name"] for t in _CANONICAL_MCP_TOOLS)
LEGACY_TO_CANONICAL_TOOL = {
    t["name"].replace("engramvault_", "memoria_", 1): t["name"] for t in _CANONICAL_MCP_TOOLS
}

MCP_TOOLS_SCHEMA: List[Dict[str, Any]] = _CANONICAL_MCP_TOOLS + _build_legacy_aliases(_CANONICAL_MCP_TOOLS)
