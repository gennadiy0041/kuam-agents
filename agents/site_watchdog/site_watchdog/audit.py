"""ИИ-аудит содержания сайта.

Два способа запуска с одинаковыми промптом, схемой и проверкой результата:
1) Claude API через официальный SDK `anthropic` (нужен ключ ANTHROPIC_API_KEY или профиль `ant auth login`);
2) «внешний исполнитель» — например, задача по расписанию в приложении Claude: команда
   `audit --prepare-only` готовит вход, исполнитель пишет JSON по схеме, `audit --ingest FILE` его принимает.
"""

from __future__ import annotations

import json
from pathlib import Path

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "audit_system.md"

SEVERITIES = ["high", "medium", "low"]
CATEGORIES = ["доступность", "актуальность", "полнота", "противоречие", "ссылки", "безопасность",
              "обязательная публикация"]
CHECK_STATUSES = ["выполнено", "частично", "не найдено", "не проверено"]

AUDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "2–4 предложения: главное за неделю"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": SEVERITIES},
                    "category": {"type": "string", "enum": CATEGORIES},
                    "urls": {"type": "array", "items": {"type": "string"}},
                    "problem": {"type": "string"},
                    "evidence": {"type": "string"},
                    "fix": {"type": "string"},
                    "addressee": {"type": "string"},
                },
                "required": ["severity", "category", "urls", "problem", "evidence", "fix", "addressee"],
                "additionalProperties": False,
            },
        },
        "checklist": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "status": {"type": "string", "enum": CHECK_STATUSES},
                    "comment": {"type": "string"},
                },
                "required": ["id", "status", "comment"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "findings", "checklist"],
    "additionalProperties": False,
}


class AuditError(RuntimeError):
    pass


def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_user_content(facts_list: list[dict], status_run: dict | None, cfg: dict) -> str:
    status_compact = []
    if status_run:
        for r in status_run["results"]:
            status_compact.append({
                "url": r["url"], "status": r["status"],
                "issues": [{"severity": i["severity"], "title": i["title"], "details": i["details"]}
                           for i in r["issues"]],
            })
    payload = {
        "organization": cfg["organization"],
        "addressees": cfg.get("addressees", {}),
        "checklist_definitions": [{k: c[k] for k in ("id", "item", "source")} for c in cfg.get("checklist", [])],
        "availability": status_compact,
        "sites": facts_list,
    }
    return ("Факты для аудита (JSON). Верни результат строго по схеме.\n\n"
            + json.dumps(payload, ensure_ascii=False, indent=1))


def run_api(cfg: dict, system: str, user: str) -> dict:
    """Вызов Claude API. Бросает AuditError с понятным текстом при любой проблеме."""
    try:
        import anthropic
    except ImportError as exc:
        raise AuditError("не установлен пакет anthropic (pip install -r requirements.txt)") from exc

    acfg = cfg["audit"]
    try:
        client = anthropic.Anthropic()
        response = client.beta.messages.create(
            model=acfg["model"],
            max_tokens=acfg["max_tokens"],
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": acfg["effort"],
                           "format": {"type": "json_schema", "schema": AUDIT_SCHEMA}},
            system=system,
            messages=[{"role": "user", "content": user}],
        )
    except anthropic.AuthenticationError as exc:
        raise AuditError("Claude API: ключ не принят (проверьте ANTHROPIC_API_KEY)") from exc
    except anthropic.PermissionDeniedError as exc:
        raise AuditError("Claude API: у ключа нет доступа к модели") from exc
    except anthropic.RateLimitError as exc:
        raise AuditError("Claude API: превышен лимит запросов, повторите позже") from exc
    except anthropic.BadRequestError as exc:
        raise AuditError(f"Claude API: некорректный запрос — {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise AuditError(f"Claude API: ошибка {exc.status_code} — {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise AuditError("Claude API: нет связи с сервером") from exc
    except anthropic.AnthropicError as exc:
        raise AuditError(f"Claude API: {exc}") from exc
    except TypeError as exc:  # так SDK сообщает, что не нашёл ни ключа, ни профиля
        if "authentication" in str(exc).lower():
            raise AuditError("Claude API: не найден ключ — задайте ANTHROPIC_API_KEY "
                             "или выполните `ant auth login`") from exc
        raise

    if response.stop_reason == "refusal":
        raise AuditError("Claude API: модель отказалась выполнять запрос")
    if response.stop_reason == "max_tokens":
        raise AuditError("Claude API: ответ обрезан по max_tokens — увеличьте audit.max_tokens")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise AuditError("Claude API: в ответе нет текста")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise AuditError("Claude API: ответ не является JSON") from exc


def validate(result: dict, facts_list: list[dict], cfg: dict) -> tuple[dict, list[str]]:
    """Проверка по схеме и «заземление»: каждое замечание должно ссылаться на известный URL."""
    problems: list[str] = []
    if not isinstance(result, dict):
        raise AuditError("результат аудита не объект JSON")
    for key in ("summary", "findings", "checklist"):
        if key not in result:
            raise AuditError(f"в результате нет поля {key}")
    if not isinstance(result["summary"], str):
        raise AuditError("поле summary должно быть строкой")
    if not isinstance(result["findings"], list) or not isinstance(result["checklist"], list):
        raise AuditError("поля findings и checklist должны быть списками")
    known = set()
    for facts in facts_list:
        known.add(facts["start_url"])
        known.update(p["url"] for p in facts.get("pages", []))
        known.update(b["url"] for b in facts.get("broken_links", []))
        known.update(i["href"] for i in facts.get("insecure_links", []))
        for item in facts.get("checklist", []):
            known.update(p["url"] for p in item.get("pages", []))
    known.update(t["url"] for t in cfg["targets"])
    norm = {u.rstrip("/") for u in known}

    text_fields = ("severity", "category", "problem", "evidence", "fix", "addressee")
    kept = []
    for i, f in enumerate(result["findings"]):
        if not isinstance(f, dict):
            problems.append(f"замечание {i + 1} отброшено: не объект")
            continue
        label = str(f.get("problem", ""))[:60]
        missing = [k for k in (*text_fields, "urls") if k not in f]
        if missing:
            problems.append(f"замечание {i + 1} отброшено: нет полей {', '.join(missing)}")
            continue
        if not all(isinstance(f[k], str) for k in text_fields) or not isinstance(f["urls"], list)                 or not all(isinstance(u, str) for u in f["urls"]):
            problems.append(f"замечание «{label}» отброшено: неверные типы полей")
            continue
        if f["severity"] not in SEVERITIES:
            f["severity"] = "medium"
        unknown = [u for u in f["urls"] if u.rstrip("/") not in norm]
        if not f["urls"] or len(unknown) == len(f["urls"]):
            problems.append(f"замечание «{label}» отброшено: URL нет среди проверенных фактов")
            continue
        if unknown:
            f["urls"] = [u for u in f["urls"] if u not in unknown]
            problems.append(f"из замечания «{label}» убраны непроверенные URL: {', '.join(unknown)}")
        if not f["evidence"].strip():
            problems.append(f"замечание «{label}» отброшено: нет доказательства")
            continue
        kept.append(f)
    result["findings"] = sorted(kept, key=lambda f: SEVERITIES.index(f["severity"]))
    ids = {c["id"] for c in cfg.get("checklist", [])}
    checklist = []
    for c in result["checklist"]:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or c["id"] not in ids:
            continue
        if not isinstance(c.get("status"), str) or c["status"] not in CHECK_STATUSES or not isinstance(c.get("comment"), str):
            problems.append(f"пункт чек-листа {c.get('id')} отброшен: неверный статус или комментарий")
            continue
        checklist.append(c)
    result["checklist"] = checklist
    return result, problems
