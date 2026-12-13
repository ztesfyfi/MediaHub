from urllib.parse import urlsplit


def parse_source_lines(content: str, max_items: int = 500) -> tuple[list[tuple[int, str, str]], list[dict[str, str]]]:
    """Parse a human-maintained source list.

    Supported lines:
      https://example.com/tvbox.json
      My source,https://example.com/tvbox.json
      My source|https://example.com/tvbox.json

    Blank lines and lines beginning with # or ; are ignored. This parser does
    not fetch URLs; every URL is validated later by the normal Source schema.
    """
    if len(content.encode("utf-8")) > 512 * 1024:
        raise ValueError("导入文本不能超过 512 KB")

    items: list[tuple[int, str, str]] = []
    errors: list[dict[str, str]] = []
    seen: set[str] = set()

    for line_number, raw in enumerate(content.lstrip("\ufeff").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue

        name = ""
        url = line
        for separator in (",", "|"):
            if separator in line:
                candidate_name, candidate_url = line.split(separator, 1)
                if candidate_url.strip().lower().startswith(("http://", "https://")):
                    name, url = candidate_name.strip(), candidate_url.strip()
                    break

        url = url.strip()
        if not url.lower().startswith(("http://", "https://")):
            errors.append({"line": str(line_number), "message": "未识别到 HTTP/HTTPS 地址", "value": line[:200]})
            continue
        if url in seen:
            errors.append({"line": str(line_number), "message": "导入文本中重复的地址已跳过", "value": url[:200]})
            continue
        seen.add(url)

        if not name:
            parts = urlsplit(url)
            name = parts.hostname or f"导入来源 {line_number}"
        items.append((line_number, name[:120], url))

        if len(items) > max_items:
            raise ValueError(f"单次最多导入 {max_items} 条来源")

    return items, errors
