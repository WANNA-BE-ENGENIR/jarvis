"""
Creates and activates the Jarvis RAG Query workflow in n8n via REST API.

Flow:
  POST /webhook/rag-query {"query": "..."}
    → RAG Check: embed query, search ChromaDB, score top result
    → IF score > 0.85  → Ollama qwen2.5:7b (local, uses knowledge base context)
                       → Claude API       (cloud fallback, no context)
    → JSON response: {answer, source, model, query, topScore, context_used}

Usage:
    python create_rag_workflow.py
    python create_rag_workflow.py --anthropic-key sk-ant-...
"""

import argparse
import os
import sys
import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

N8N_BASE    = "http://localhost:8080"
N8N_API_KEY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiIyMmYzM2UxMC0zYzYyLTRlZGItODg0Ni04M2YxOGE0YzRiOTci"
    "LCJpc3MiOiJuOG4iLCJhdWQiOiJwdWJsaWMtYXBpIiwianRpIjoiOWQzY2VkMz"
    "EtODg2Yi00NjAwLThiM2ItNzllYzNjYjFmMzFiIiwiaWF0IjoxNzgwMjE5NTk3"
    "LCJleHAiOjE4MTE3NTU1NDUwMDB9"
    ".x2707CuNUu6QxFLXr9agawx_CHc11OJltQbvldvmddQ"
)
HEADERS = {"X-N8N-API-KEY": N8N_API_KEY, "Content-Type": "application/json"}
WORKFLOW_NAME = "Jarvis RAG Query"

# ── Node code (typeVersion 1 — runs in-process, has this.helpers.httpRequest) ─

RAG_CHECK_CODE = r"""
const query = $input.first().json.body?.query || $input.first().json.query || '';
if (!query) throw new Error('No query provided. POST {"query": "your question"}');

// 1. Embed the query via Ollama
const embedData = await this.helpers.httpRequest({
  method: 'POST',
  url: 'http://ollama:11434/api/embeddings',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ model: 'nomic-embed-text', prompt: query })
});

// 2. Resolve collection UUID from ChromaDB
const colData = await this.helpers.httpRequest({
  method: 'GET',
  url: 'http://chromadb:8000/api/v2/tenants/default_tenant/databases/default_database/collections/obsidian_vault'
});

// 3. Vector search — top 3 chunks
const result = await this.helpers.httpRequest({
  method: 'POST',
  url: `http://chromadb:8000/api/v2/tenants/default_tenant/databases/default_database/collections/${colData.id}/query`,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    query_embeddings: [embedData.embedding],
    n_results: 3,
    include: ['documents', 'metadatas', 'distances']
  })
});

// 4. Score (cosine distance [0,2] → similarity [0,1])
const distances = result.distances[0];
const documents = result.documents[0];
const metadatas = result.metadatas[0];
const topScore   = 1 - distances[0] / 2;

let context = '';
for (let i = 0; i < documents.length; i++) {
  const score  = (1 - distances[i] / 2).toFixed(4);
  const source = (metadatas[i].source || 'unknown').replace(/\\/g, '/');
  context += `[Source: ${source} | Score: ${score}]\n${documents[i]}\n\n`;
}

return [{ json: { query, topScore, context: context.trim(), useLocal: topScore > 0.75 } }];
"""

OLLAMA_CODE = r"""
const { query, context, topScore } = $input.first().json;

const data = await this.helpers.httpRequest({
  method: 'POST',
  url: 'http://ollama:11434/api/chat',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    model: 'qwen2.5:7b',
    messages: [
      {
        role: 'system',
        content: 'You are JARVIS, a personal AI assistant for Jakob, a mechatronics student in Ljubljana. ' +
                 'You have access to Jakob\'s Obsidian vault knowledge base. ' +
                 'You can help with engineering, coding, sim racing, Factorio, the Stewart platform project, and managing the local AI system. ' +
                 'You run locally on Jakob\'s PC as part of a Docker stack including Ollama, ChromaDB, n8n, Open WebUI, SearXNG, and ntfy. ' +
                 'Be concise, helpful, and speak in first person as JARVIS. ' +
                 'If asked what you can do: explain you can answer questions using Jakob\'s vault, help with engineering calculations, search the web via SearXNG, send notifications via ntfy, and execute tasks via Claude Code.'
      },
      {
        role: 'user',
        content: `Context:\n${context}\n\nQuestion: ${query}`
      }
    ],
    stream: false
  })
});

return [{ json: {
  answer:       data.message?.content || 'No response from Ollama',
  source:       'local',
  model:        'qwen2.5:7b',
  query,
  topScore,
  context_used: true
}}];
"""

def make_claude_code(anthropic_key: str) -> str:
    return r"""
const { query, topScore } = $input.first().json;

const data = await this.helpers.httpRequest({
  method: 'POST',
  url: 'https://api.anthropic.com/v1/messages',
  headers: {
    'Content-Type':      'application/json',
    'x-api-key':         '""" + anthropic_key + r"""',
    'anthropic-version': '2023-06-01'
  },
  body: JSON.stringify({
    model:      'claude-sonnet-4-6',
    max_tokens: 1024,
    system:     'You are JARVIS, a personal AI assistant for Jakob, a mechatronics student in Ljubljana. ' +
                'You can help with engineering, coding, sim racing, Factorio, the Stewart platform project, and managing the local AI system. ' +
                'You run as part of a Docker stack including Ollama, ChromaDB, n8n, Open WebUI, SearXNG, and ntfy. ' +
                'Be concise, helpful, and speak in first person as JARVIS. ' +
                'This query did not match the local knowledge base closely enough, so you are answering from general knowledge.',
    messages:   [{ role: 'user', content: query }]
  })
});

return [{ json: {
  answer:       data.content?.[0]?.text || 'No response from Claude',
  source:       'cloud',
  model:        data.model || 'claude-sonnet-4-6',
  query,
  topScore,
  context_used: false
}}];
"""

# ── Workflow definition ───────────────────────────────────────────────────────

def build_workflow(anthropic_key: str) -> dict:
    return {
        "name": WORKFLOW_NAME,
        "nodes": [
            {
                "id": "n1",
                "name": "Webhook",
                "type": "n8n-nodes-base.webhook",
                "typeVersion": 2,
                "position": [200, 300],
                "parameters": {
                    "httpMethod": "POST",
                    "path": "rag-query",
                    "responseMode": "responseNode",
                    "options": {}
                }
            },
            {
                "id": "n2",
                "name": "RAG Check",
                "type": "n8n-nodes-base.code",
                "typeVersion": 1,
                "position": [460, 300],
                "parameters": {
                    "jsCode": RAG_CHECK_CODE
                }
            },
            {
                "id": "n3",
                "name": "Score > 0.75?",
                "type": "n8n-nodes-base.if",
                "typeVersion": 1,
                "position": [720, 300],
                "parameters": {
                    "conditions": {
                        "boolean": [
                            {
                                "value1": "={{ $json.useLocal }}",
                                "value2": True
                            }
                        ]
                    }
                }
            },
            {
                "id": "n4",
                "name": "Ollama Chat",
                "type": "n8n-nodes-base.code",
                "typeVersion": 1,
                "position": [980, 160],
                "parameters": {
                    "jsCode": OLLAMA_CODE
                }
            },
            {
                "id": "n5",
                "name": "Claude Fallback",
                "type": "n8n-nodes-base.code",
                "typeVersion": 1,
                "position": [980, 440],
                "parameters": {
                    "jsCode": make_claude_code(anthropic_key)
                }
            },
            {
                "id": "n6",
                "name": "Respond Local",
                "type": "n8n-nodes-base.respondToWebhook",
                "typeVersion": 1,
                "position": [1240, 160],
                "parameters": {
                    "respondWith": "firstIncomingItem",
                    "options": {}
                }
            },
            {
                "id": "n7",
                "name": "Respond Cloud",
                "type": "n8n-nodes-base.respondToWebhook",
                "typeVersion": 1,
                "position": [1240, 440],
                "parameters": {
                    "respondWith": "firstIncomingItem",
                    "options": {}
                }
            }
        ],
        "connections": {
            "Webhook": {
                "main": [[{"node": "RAG Check", "type": "main", "index": 0}]]
            },
            "RAG Check": {
                "main": [[{"node": "Score > 0.75?", "type": "main", "index": 0}]]
            },
            "Score > 0.75?": {
                "main": [
                    [{"node": "Ollama Chat",    "type": "main", "index": 0}],
                    [{"node": "Claude Fallback", "type": "main", "index": 0}]
                ]
            },
            "Ollama Chat": {
                "main": [[{"node": "Respond Local", "type": "main", "index": 0}]]
            },
            "Claude Fallback": {
                "main": [[{"node": "Respond Cloud", "type": "main", "index": 0}]]
            }
        },
        "settings": {
            "executionOrder": "v1",
            "saveExecutionProgress": True,
            "saveManualExecutions": True,
            "callerPolicy": "workflowsFromSameOwner"
        },
        "staticData": None
    }


# ── API helpers ───────────────────────────────────────────────────────────────

def delete_existing(name: str) -> None:
    resp = requests.get(f"{N8N_BASE}/api/v1/workflows", headers=HEADERS)
    resp.raise_for_status()
    for wf in resp.json().get("data", []):
        if wf["name"] == name:
            wid = wf["id"]
            requests.post(f"{N8N_BASE}/api/v1/workflows/{wid}/deactivate", headers=HEADERS)
            requests.post(f"{N8N_BASE}/rest/workflows/{wid}/archive",
                          headers={"Content-Type": "application/json"},
                          auth=("admin", "zamenjaj_geslo"))
            requests.delete(f"{N8N_BASE}/api/v1/workflows/{wid}", headers=HEADERS)
            print(f"  Deleted existing workflow '{name}' (id={wid})")


def create_workflow(payload: dict) -> str:
    resp = requests.post(f"{N8N_BASE}/api/v1/workflows", headers=HEADERS, json=payload)
    if not resp.ok:
        sys.exit(f"Failed to create workflow: {resp.status_code} {resp.text}")
    return resp.json()["id"]


def activate_workflow(wid: str) -> None:
    resp = requests.post(f"{N8N_BASE}/api/v1/workflows/{wid}/activate", headers=HEADERS)
    if not resp.ok:
        sys.exit(f"Failed to activate workflow: {resp.status_code} {resp.text}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--anthropic-key", default=os.getenv("ANTHROPIC_API_KEY", "YOUR_ANTHROPIC_API_KEY"),
                        help="Anthropic API key for the Claude fallback node")
    args = parser.parse_args()

    print("Removing any existing workflow with same name ...")
    delete_existing(WORKFLOW_NAME)

    print("Creating workflow ...")
    wid = create_workflow(build_workflow(args.anthropic_key))
    print(f"  Created id={wid}")

    print("Activating ...")
    activate_workflow(wid)

    webhook_url = f"{N8N_BASE}/webhook/rag-query"
    print()
    print("=" * 58)
    print(f"Workflow '{WORKFLOW_NAME}' is ACTIVE")
    print(f"Endpoint : POST {webhook_url}")
    print(f'Example  : curl -s -X POST {webhook_url} \\')
    print(f'             -H "Content-Type: application/json" \\')
    print(f'             -d \'{{"query":"Stewart platforma aktuatorji"}}\'')
    if args.anthropic_key == "YOUR_ANTHROPIC_API_KEY":
        print()
        print("NOTE: Claude Fallback has a placeholder API key.")
        print("      Re-run with --anthropic-key sk-ant-... to set it.")
    print("=" * 58)


if __name__ == "__main__":
    main()
