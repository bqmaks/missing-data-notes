#!/usr/bin/env python3
"""Конвертирует посты из выгрузки Telegram (result.json) в Markdown для Quarto.

Использование:
    python3 scripts/tg2md.py ../result.json 331 332 335-340 > _import/new.md

Скрипт печатает черновой Markdown: по блоку на пост с маркером
<!-- tg:ID дата --> и строкой-ссылкой на пост (div .tg-source).
Строки из одних хэштегов (#NA, #CI) отбрасываются, «ё» заменяется на «е».
Дальше текст правится руками (заголовки с явными id {#sec-...}, опечатки)
и переносится в главу. Фото копируются в images/ (флаг --copy-photos).
"""
import argparse
import json
import os
import re
import shutil
import sys

CHANNEL = "tabulated_stats"

# --- обычные сообщения (text_entities) -------------------------------------

ESC = re.compile(r"([\\`*_\[\]$<>@~^|])")


def esc(s: str) -> str:
    return ESC.sub(r"\\\1", s)


def wrap(seg: str, left: str, right: str) -> str:
    """Оборачивает сегмент в разметку, вынося крайние пробелы наружу."""
    if not seg.strip():
        return seg
    m = re.match(r"^(\s*)(.*?)(\s*)$", seg, re.S)
    return f"{m.group(1)}{left}{m.group(2)}{right}{m.group(3)}"


def entity_md(e: dict) -> str:
    t, s = e["type"], e["text"]
    parts = s.split("\n")
    if t in ("plain", "phone", "cashtag", "bot_command", "mention_name"):
        return esc(s)
    if t == "hashtag":
        return esc(s)
    if t == "bold":
        return "\n".join(wrap(esc(p), "**", "**") for p in parts)
    if t == "italic":
        return "\n".join(wrap(esc(p), "*", "*") for p in parts)
    if t == "underline":
        return "\n".join(wrap(esc(p), "[", "]{.underline}") for p in parts)
    if t == "strikethrough":
        return "\n".join(wrap(esc(p), "~~", "~~") for p in parts)
    if t == "spoiler":
        return esc(s)
    if t == "code":
        tick = "``" if "`" in s else "`"
        pad = " " if "`" in s else ""
        return "\n".join(wrap(p, tick + pad, pad + tick) for p in parts)
    if t == "pre":
        lang = e.get("language", "")
        return f"\n```{lang}\n{s}\n```\n"
    if t == "text_link":
        return "\n".join(wrap(esc(p), "[", f"]({e['href']})") for p in parts)
    if t in ("link", "email"):
        return f"<{s}>" if t == "link" else s
    if t == "mention":
        return f"[{esc(s)}](https://t.me/{s.lstrip('@')})"
    if t == "blockquote":
        return "\n".join("> " + p for p in s.split("\n"))
    print(f"warning: unknown entity {t}", file=sys.stderr)
    return esc(s)


LIST_RE = re.compile(r"^\s*(?:[–—\-•·]\s+)(.*)$")
OL_RE = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")


def lines_to_blocks(text: str) -> str:
    """Строки Telegram -> абзацы и списки Markdown."""
    out, prev = [], None
    for line in text.split("\n"):
        if not line.strip():
            prev = None
            continue
        m_ul, m_ol = LIST_RE.match(line), OL_RE.match(line)
        if m_ul:
            kind, item = "ul", "- " + m_ul.group(1)
        elif m_ol:
            kind, item = "ol", f"{m_ol.group(1)}. " + m_ol.group(2)
        else:
            kind, item = "p", line.strip()
        if not (kind == prev and kind in ("ul", "ol")):
            out.append("")
        out.append(item)
        prev = kind
    return "\n".join(out).strip() + "\n"


def plain_message_md(m: dict) -> str:
    raw = "".join(entity_md(e) for e in m.get("text_entities", []))
    return lines_to_blocks(raw)


# --- сообщения Premium-редактора (rich_message) -----------------------------

def rich_inline(n) -> str:
    if n is None:
        return ""
    if isinstance(n, list):
        return "".join(rich_inline(x) for x in n)
    t = n.get("type")
    if t == "plain":
        return esc(n["text"])
    if t == "empty":
        return ""
    if t == "concat":
        return "".join(rich_inline(x) for x in n["text"])
    if t == "bold":
        return "\n".join(wrap(p, "**", "**") for p in rich_inline(n["text"]).split("\n"))
    if t == "italic":
        return "\n".join(wrap(p, "*", "*") for p in rich_inline(n["text"]).split("\n"))
    if t == "underline":
        return wrap(rich_inline(n["text"]), "[", "]{.underline}")
    if t in ("strikethrough", "strike"):
        return wrap(rich_inline(n["text"]), "~~", "~~")
    if t in ("fixed", "code"):
        return "`" + rich_inline(n["text"]).replace("\\", "") + "`"
    if t == "math":
        return "$" + n["source"].strip() + "$"
    if t in ("text_link", "url"):
        href = n.get("href") or n.get("url")
        return wrap(rich_inline(n["text"]), "[", f"]({href})")
    if t == "hashtag":
        return esc(n["text"]) if isinstance(n["text"], str) else rich_inline(n["text"])
    print(f"warning: unknown rich inline {t}: {json.dumps(n, ensure_ascii=False)[:200]}",
          file=sys.stderr)
    return rich_inline(n.get("text"))


def rich_table(b: dict) -> str:
    rows = [[rich_inline(c["text"]).replace("\n", " ").replace("|", "\\|")
             for c in r["cells"]] for r in b["rows"]]
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    header = rows[0] if all(c.get("header") for c in b["rows"][0]["cells"]) else [""] * ncol
    body = rows[1:] if header is rows[0] else rows
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * ncol) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def rich_message_md(m: dict) -> str:
    out = []
    for b in m["rich_message"]["blocks"]:
        t = b["type"]
        if t == "paragraph":
            out.append(lines_to_blocks(rich_inline(b["text"])))
        elif t == "math":
            out.append(f"$$\n{b['formula'].strip()}\n$$\n")
        elif t == "table":
            out.append(rich_table(b) + "\n")
        elif t in ("heading", "header", "title", "subtitle"):
            out.append("### " + rich_inline(b.get("text")) + "\n")
        else:
            print(f"warning: unknown rich block {t}", file=sys.stderr)
            out.append(f"<!-- unknown block {t} -->\n")
    return "\n".join(x for x in out if x.strip())


# --- опрос ------------------------------------------------------------------

def poll_md(m: dict) -> str:
    p = m["poll"]
    lines = [f"**Опрос.** {esc(p['question'])}", "",
             "| Вариант ответа | Голосов |", "|---|---:|"]
    for a in p["answers"]:
        lines.append(f"| {esc(a['text'])} | {a['voters']} |")
    lines += ["", f"Проголосовали: {p['total_voters']}."]
    return "\n".join(lines) + "\n"


# --- сборка -----------------------------------------------------------------

def parse_ids(specs):
    ids = []
    for s in specs:
        if "-" in s:
            a, b = s.split("-")
            ids += list(range(int(a), int(b) + 1))
        else:
            ids.append(int(s))
    return ids


HASHTAG_LINE = re.compile(r"^(?:\\?#\w+\s*)+$")


def tidy(md: str) -> str:
    md = md.replace("ё", "е").replace("Ё", "Е")
    lines = [l for l in md.split("\n") if not HASHTAG_LINE.match(l.strip())]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


def message_md(m: dict, export_dir: str, copy_photos: str | None) -> str:
    date = m["date"][:16].replace("T", " ")
    d = m["date"][:10].split("-")
    ddmmyyyy = f"{d[2]}.{d[1]}.{d[0]}"
    head = f"<!-- tg:{m['id']} {date} -->"
    parts = [head]
    if "photo" in m:
        src = m["photo"]
        name = f"tg-{m['id']}{os.path.splitext(src)[1]}"
        if copy_photos and os.path.exists(os.path.join(export_dir, src)):
            os.makedirs(copy_photos, exist_ok=True)
            shutil.copy2(os.path.join(export_dir, src), os.path.join(copy_photos, name))
        parts.append(f'![](images/{name}){{fig-alt=""}}')
    if "poll" in m:
        parts.append(poll_md(m))
    if "rich_message" in m:
        parts.append(tidy(rich_message_md(m)))
    elif m.get("text_entities"):
        parts.append(tidy(plain_message_md(m)))
    parts.append(f"::: tg-source\n[Пост от {ddmmyyyy}](https://t.me/{CHANNEL}/{m['id']})\n:::")
    return "\n\n".join(p.strip("\n") for p in parts) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", help="путь к result.json")
    ap.add_argument("ids", nargs="+", help="id постов: 331 332 335-340")
    ap.add_argument("--copy-photos", metavar="DIR",
                    help="скопировать фото постов в DIR под именами tg-<id>.jpg")
    a = ap.parse_args()
    data = json.load(open(a.export, encoding="utf-8"))
    by_id = {m["id"]: m for m in data["messages"]}
    export_dir = os.path.dirname(os.path.abspath(a.export))
    for i in parse_ids(a.ids):
        if i not in by_id:
            print(f"<!-- tg:{i} нет в выгрузке -->\n")
            continue
        print(message_md(by_id[i], export_dir, a.copy_photos))


if __name__ == "__main__":
    main()
