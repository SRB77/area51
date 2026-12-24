#!/usr/bin/env python3
"""
One-time offline extractor for Striver's free A2Z DSA Sheet (Take You Forward).

Supports:
  1. Local saved JSON or HTML snapshot:
       python3 scripts/extract_a2z.py --input data/raw/a2z_snapshot.json
       python3 scripts/extract_a2z.py --input data/raw/a2z_page.html
  2. Live public page fetch (falls back cleanly with a clear error if blocked):
       python3 scripts/extract_a2z.py --fetch
       python3 scripts/extract_a2z.py --fetch https://takeuforward.org/strivers-a2z-dsa-course/strivers-a2z-dsa-course-sheet-2/
  3. Cross-verification against another normalized JSON file:
       python3 scripts/extract_a2z.py --input data/raw/a2z_snapshot.json --compare data/sheets/striver_a2z.v1.0.json

Zero external Python dependencies (stdlib only).
Never copies problem statements or written editorials—metadata and URLs only.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_TUF_URL = "https://takeuforward.org/prep-hub/strivers-a2z-dsa-sheet"
DEFAULT_OUTPUT = Path("data/sheets/striver_a2z.v1.0.json")

DIFFICULTY_MAP = {
    "0": "Easy",
    "1": "Medium",
    "2": "Hard",
    "basic": "Basic",
    "core": "Medium",
    "pro": "Hard",
    "easy": "Easy",
    "medium": "Medium",
    "hard": "Hard",
    "beginner": "Basic",
}

LC_SLUG_RE = re.compile(r"leetcode\.com/problems/([^/?#]+)", re.IGNORECASE)
NEXT_DATA_RE = re.compile(
    r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
NEXT_F_PUSH_RE = re.compile(
    r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>',
    re.DOTALL,
)


def slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "untitled"


def clean_url(url: Any) -> Optional[str]:
    if not isinstance(url, str):
        return None
    u = html.unescape(url).strip()
    if not u:
        return None
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith("http://"):
        u = "https://" + u[len("http://") :]
    if not u.startswith("https://"):
        return None
    return u


def extract_leetcode_slug(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    m = LC_SLUG_RE.search(url)
    return m.group(1).lower().strip("/") if m else None


def normalize_difficulty(value: Any) -> str:
    if value is None:
        return "Easy"
    key = str(value).strip().lower()
    if key in DIFFICULTY_MAP:
        return DIFFICULTY_MAP[key]
    for label in ("basic", "easy", "medium", "hard"):
        if label in key:
            return label.capitalize()
    return "Easy"


def normalize_step_title(raw: str) -> Tuple[Optional[int], str]:
    text = str(raw or "").strip()
    m = re.match(r"^step\s*(\d+)\s*[:.\-]\s*(.+)$", text, re.IGNORECASE)
    if m:
        return int(m.group(1)), m.group(2).strip()
    return None, text


def normalize_lec_title(raw: str) -> Tuple[Optional[int], str]:
    text = str(raw or "").strip()
    m = re.match(r"^(?:lec|lecture|sub[- ]?step)\s*(\d+)\s*[:.\-]\s*(.+)$", text, re.IGNORECASE)
    if m:
        return int(m.group(1)), m.group(2).strip()
    return None, text


def find_first_str(obj: Dict[str, Any], keys: Tuple[str, ...]) -> Optional[str]:
    for k in keys:
        if k in obj and isinstance(obj[k], str) and obj[k].strip():
            return obj[k].strip()
    return None


def pick_links(topic: Dict[str, Any]) -> Dict[str, Any]:
    """Collect every link exposed by the free TUF A2Z sheet entry."""
    leetcode_url = clean_url(
        find_first_str(topic, ("lc_link", "leetcode_link", "leetcode_url", "lcLink"))
    )
    tuf_url = clean_url(
        find_first_str(
            topic,
            (
                "plus_link",
                "tuf_link",
                "tuf_url",
                "practice_link",
                "p_link",
                "tufLink",
                "plusLink",
            ),
        )
    )
    gfg_url = clean_url(
        find_first_str(topic, ("gfg_link", "gfg_url", "gfgLink"))
    )
    youtube_url = clean_url(
        find_first_str(topic, ("yt_link", "youtube_link", "youtube_url", "ytLink"))
    )
    article_url = clean_url(
        find_first_str(topic, ("post_link", "article_link", "article_url", "postLink"))
    )

    extra_links: Dict[str, str] = {}
    cs_url = clean_url(
        find_first_str(topic, ("cs_link", "codestudio_link", "codingninjas_link"))
    )
    if cs_url:
        extra_links["codestudio_url"] = cs_url

    # If a generic practice_url is already present, route it by domain.
    generic = clean_url(find_first_str(topic, ("practice_url", "url", "link")))
    if generic:
        host = urllib.parse.urlparse(generic).netloc.lower()
        if "leetcode.com" in host and not leetcode_url:
            leetcode_url = generic
        elif "takeuforward.org" in host and not tuf_url:
            tuf_url = generic
        elif "geeksforgeeks.org" in host and not gfg_url:
            gfg_url = generic
        elif "youtube.com" in host or "youtu.be" in host:
            if not youtube_url:
                youtube_url = generic
        else:
            extra_links.setdefault("other_url", generic)

    # Secondary link check if article_url is actually a TUF problem engine URL
    if not tuf_url and article_url and "takeuforward.org" in article_url:
        # Keep article_url as-is; only promote /plus/ or /problems/ to tuf_url
        if "/problems/" in article_url or "/plus/" in article_url:
            tuf_url = article_url

    leetcode_slug = extract_leetcode_slug(leetcode_url) or find_first_str(
        topic, ("leetcode_slug",)
    )

    if leetcode_url:
        primary_platform = "leetcode"
        practice_url = leetcode_url
    elif tuf_url:
        primary_platform = "tuf"
        practice_url = tuf_url
    elif gfg_url:
        primary_platform = "gfg"
        practice_url = gfg_url
    else:
        primary_platform = "tuf"
        practice_url = article_url

    result: Dict[str, Any] = {
        "primary_platform": primary_platform,
        "practice_url": practice_url,
        "leetcode_url": leetcode_url,
        "leetcode_slug": leetcode_slug,
        "tuf_url": tuf_url,
        "gfg_url": gfg_url,
        "youtube_url": youtube_url,
        "article_url": article_url,
    }
    if extra_links:
        result["extra_links"] = extra_links
    return result


def build_item(
    order_index: int,
    step_number: int,
    step_title: str,
    lec_number: int,
    lec_title: str,
    title: str,
    difficulty: Any,
    links: Dict[str, Any],
) -> Dict[str, Any]:
    title = html.unescape(str(title)).strip()
    lc_slug = links.get("leetcode_slug")
    if lc_slug:
        canonical_key = f"leetcode:{lc_slug}"
    elif links.get("primary_platform") == "tuf":
        canonical_key = f"tuf:{slugify(title)}"
    elif links.get("primary_platform") == "gfg":
        canonical_key = f"gfg:{slugify(title)}"
    else:
        canonical_key = f"sheet:{order_index}-{slugify(title)}"

    item: Dict[str, Any] = {
        "order_index": order_index,
        "step_number": step_number,
        "step_title": step_title,
        "lec_number": lec_number,
        "lec_title": lec_title,
        "canonical_key": canonical_key,
        "title": title,
        "difficulty": normalize_difficulty(difficulty),
        "primary_platform": links["primary_platform"],
        "practice_url": links["practice_url"],
        "leetcode_url": links["leetcode_url"],
        "leetcode_slug": lc_slug,
        "tuf_url": links["tuf_url"],
        "gfg_url": links["gfg_url"],
        "youtube_url": links["youtube_url"],
        "article_url": links["article_url"],
    }
    if "extra_links" in links:
        item["extra_links"] = links["extra_links"]
    return item


def find_sheet_array(data: Any) -> Optional[List[Dict[str, Any]]]:
    """Recursively locate a list of steps (each containing sub_steps/topics)."""
    if isinstance(data, list) and data and isinstance(data[0], dict):
        keys = set(data[0].keys())
        if keys & {"sub_steps", "subSteps", "lectures", "step_title", "step_no"}:
            return data
        if "items" in data[0] and isinstance(data[0]["items"], list):
            return data
    if isinstance(data, dict):
        for preferred in ("sheetData", "steps", "data", "pageProps", "props"):
            if preferred in data:
                found = find_sheet_array(data[preferred])
                if found:
                    return found
        for v in data.values():
            found = find_sheet_array(v)
            if found:
                return found
    return None


def parse_normalized_or_flat(data: Any) -> Optional[List[Dict[str, Any]]]:
    """Handle already-flat lists or our own sheet JSON shape."""
    raw_items: Optional[List[Any]] = None
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        raw_items = data["items"]
    elif isinstance(data, list) and data and isinstance(data[0], dict):
        if "title" in data[0] or "question_title" in data[0]:
            raw_items = data

    if not raw_items:
        return None

    items: List[Dict[str, Any]] = []
    for idx, row in enumerate(raw_items, start=1):
        title = find_first_str(row, ("title", "question_title", "name"))
        if not title:
            continue
        raw_step_no = row.get("step_number") or row.get("step_no") or 1
        step_title_raw = find_first_str(row, ("step_title", "step", "topic")) or "General"
        parsed_sn, clean_st = normalize_step_title(step_title_raw)
        step_no = int(raw_step_no) if str(raw_step_no).isdigit() else (parsed_sn or 1)

        raw_lec_no = row.get("lec_number") or row.get("sub_step_no") or 1
        lec_title_raw = find_first_str(row, ("lec_title", "sub_step_title", "sub_step", "lecture")) or "Problems"
        parsed_ln, clean_lt = normalize_lec_title(lec_title_raw)
        lec_no = int(raw_lec_no) if str(raw_lec_no).isdigit() else (parsed_ln or 1)

        links = pick_links(row)
        items.append(
            build_item(
                order_index=int(row.get("order_index") or idx),
                step_number=step_no,
                step_title=clean_st,
                lec_number=lec_no,
                lec_title=clean_lt,
                title=title,
                difficulty=row.get("difficulty"),
                links=links,
            )
        )
    # Re-index sequentially if any gaps existed in raw input
    for i, item in enumerate(items, start=1):
        item["order_index"] = i
    return items or None


def parse_nested_steps(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Parse TUF-style nested JSON: steps -> sub_steps -> topics."""
    items: List[Dict[str, Any]] = []
    order = 0

    for s_idx, step in enumerate(steps, start=1):
        step_title_raw = find_first_str(step, ("step_title", "title", "name")) or f"Step {s_idx}"
        parsed_sn, step_title = normalize_step_title(step_title_raw)
        step_no = step.get("step_no") or step.get("step_number") or parsed_sn or s_idx
        step_no = int(step_no) if str(step_no).isdigit() else s_idx

        sub_steps = (
            step.get("sub_steps")
            or step.get("subSteps")
            or step.get("lectures")
            or step.get("topics_group")
            or []
        )

        # Fallback: topics directly under step
        if not sub_steps and isinstance(step.get("topics"), list):
            sub_steps = [{"sub_step_no": 1, "sub_step_title": step_title, "topics": step["topics"]}]

        for l_idx, lec in enumerate(sub_steps, start=1):
            lec_title_raw = (
                find_first_str(lec, ("sub_step_title", "lec_title", "title", "name"))
                or f"Lecture {l_idx}"
            )
            parsed_ln, lec_title = normalize_lec_title(lec_title_raw)
            lec_no = lec.get("sub_step_no") or lec.get("lec_number") or parsed_ln or l_idx
            lec_no = int(lec_no) if str(lec_no).isdigit() else l_idx

            topics = lec.get("topics") or lec.get("ques") or lec.get("questions") or lec.get("problems") or []
            for topic in topics:
                if not isinstance(topic, dict):
                    continue
                title = find_first_str(topic, ("question_title", "title", "name"))
                if not title:
                    continue
                order += 1
                links = pick_links(topic)
                items.append(
                    build_item(
                        order_index=order,
                        step_number=step_no,
                        step_title=step_title,
                        lec_number=lec_no,
                        lec_title=lec_title,
                        title=title,
                        difficulty=topic.get("difficulty"),
                        links=links,
                    )
                )
    return items


def parse_json_payload(data: Any) -> List[Dict[str, Any]]:
    nested = find_sheet_array(data)
    if nested:
        items = parse_nested_steps(nested)
        if items:
            return items
    flat = parse_normalized_or_flat(data)
    if flat:
        return flat
    raise ValueError(
        "Could not recognize JSON structure. Expected TUF nested steps/sub_steps/topics "
        "or a flat list of problem objects."
    )


def _resolve_rsc_ref(value: Any, root_obj: Any) -> Any:
    """Resolve Next.js RSC internal reference strings like '$3d:props:data:...'."""
    if not isinstance(value, str) or not value.startswith("$"):
        return value
    parts = value.split(":")
    if len(parts) < 2:
        return value
    cur = root_obj
    start = 2 if parts[1] == "props" else 1
    for part in parts[start:]:
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return value
        elif isinstance(cur, dict):
            if part not in cur:
                return value
            cur = cur[part]
        else:
            return value
    return cur


def _abs_tuf_url(url: Any) -> Optional[str]:
    if not isinstance(url, str):
        return None
    u = html.unescape(url).strip()
    if not u:
        return None
    if u.startswith("/"):
        return clean_url("https://takeuforward.org" + u)
    return clean_url(u)


def parse_tuf_rsc_syllabus(raw_html: str) -> Optional[List[Dict[str, Any]]]:
    """Parse Take You Forward's Next.js App Router RSC `sheet_syllabus` payload."""
    pushes = NEXT_F_PUSH_RE.findall(raw_html)
    if not pushes:
        return None

    for push_raw in pushes:
        try:
            decoded = json.loads('"' + push_raw + '"')
        except json.JSONDecodeError:
            continue

        if '"sheet_syllabus"' not in decoded:
            continue

        for line in decoded.splitlines():
            if '"sheet_syllabus"' not in line:
                continue
            _, _, body = line.partition(":")
            bracket_idx = body.find("[")
            if bracket_idx == -1:
                continue
            try:
                payload, _ = json.JSONDecoder().raw_decode(body[bracket_idx:])
            except json.JSONDecodeError:
                continue

            if not (isinstance(payload, list) and len(payload) >= 4 and isinstance(payload[3], dict)):
                continue

            root_props = payload[3]
            syl = (
                root_props.get("data", {})
                .get("sheet", {})
                .get("sheet_syllabus")
            )
            if not isinstance(syl, dict) or "fields" not in syl or "rows" not in syl:
                continue

            fields_table = syl["fields"]
            rows = syl["rows"]

            def decode_row(idx: int) -> Dict[str, Any]:
                r = rows[idx]
                return dict(zip(fields_table[r[0]], r[1:]))

            decoded_rows = [decode_row(i) for i in range(len(rows))]
            referenced_children = set()
            for row in decoded_rows:
                for c in row.get("children") or []:
                    if isinstance(c, int):
                        referenced_children.add(c)
            root_indices = [i for i in range(len(rows)) if i not in referenced_children]

            items: List[Dict[str, Any]] = []
            order = 0

            def collect_practice(
                row_idx: int,
                step_number: int,
                step_title: str,
                lec_number: int,
                lec_title: str,
            ) -> None:
                nonlocal order
                row = decoded_rows[row_idx]
                row_type = row.get("type")
                if row_type == "category":
                    child_label = html.unescape(str(row.get("label") or lec_title)).strip()
                    next_lec_title = child_label if lec_title == step_title else f"{lec_title} > {child_label}"
                    for c_idx in row.get("children") or []:
                        if isinstance(c_idx, int):
                            collect_practice(c_idx, step_number, step_title, lec_number, next_lec_title)
                    return

                if row_type != "item" or row.get("layoutType") != "practice":
                    return

                title = html.unescape(str(row.get("label") or "")).strip()
                if not title:
                    return

                redirect_to = _resolve_rsc_ref(row.get("redirectTo"), root_props)
                item_slug = (
                    (redirect_to.get("itemSlug") if isinstance(redirect_to, dict) else None)
                    or row.get("slug")
                    or slugify(title)
                )
                item_slug = str(item_slug).strip().strip("/")

                leetcode_url = clean_url(_resolve_rsc_ref(row.get("leetcode_link"), root_props))
                leetcode_slug = extract_leetcode_slug(leetcode_url)
                tuf_url = clean_url(f"https://takeuforward.org/practice/dsa/{item_slug}")
                youtube_url = clean_url(_resolve_rsc_ref(row.get("yt_video"), root_props))
                article_url = _abs_tuf_url(_resolve_rsc_ref(row.get("free_blog_link"), root_props))

                raw_diff = _resolve_rsc_ref(row.get("difficulty"), root_props)
                tuf_tier = str(raw_diff).strip().lower() if isinstance(raw_diff, str) else None

                if leetcode_url:
                    primary_platform = "leetcode"
                    practice_url = leetcode_url
                else:
                    primary_platform = "tuf"
                    practice_url = tuf_url

                # TUF's itemSlug is unique per problem; LeetCode slugs can be shared
                # across related TUF problems (e.g. Reverse DLL vs Reverse LL).
                canonical_key = f"tuf:{item_slug}"

                order += 1
                entry: Dict[str, Any] = {
                    "order_index": order,
                    "step_number": step_number,
                    "step_title": step_title,
                    "lec_number": lec_number,
                    "lec_title": lec_title,
                    "canonical_key": canonical_key,
                    "title": title,
                    "difficulty": normalize_difficulty(raw_diff),
                    "primary_platform": primary_platform,
                    "practice_url": practice_url,
                    "leetcode_url": leetcode_url,
                    "leetcode_slug": leetcode_slug,
                    "tuf_url": tuf_url,
                    "gfg_url": None,
                    "youtube_url": youtube_url,
                    "article_url": article_url,
                }
                if tuf_tier:
                    entry["tuf_tier"] = tuf_tier
                items.append(entry)

            for step_number, root_idx in enumerate(root_indices, start=1):
                step_row = decoded_rows[root_idx]
                step_title = html.unescape(str(step_row.get("label") or f"Step {step_number}")).strip()
                children = [c for c in (step_row.get("children") or []) if isinstance(c, int)]

                lec_number = 0
                for c_idx in children:
                    child = decoded_rows[c_idx]
                    if child.get("type") == "category":
                        before_len = len(items)
                        candidate_lec = lec_number + 1
                        lec_title = html.unescape(str(child.get("label") or f"Lecture {candidate_lec}")).strip()
                        for sub_idx in child.get("children") or []:
                            if isinstance(sub_idx, int):
                                collect_practice(sub_idx, step_number, step_title, candidate_lec, lec_title)
                        if len(items) > before_len:
                            lec_number = candidate_lec
                    else:
                        if lec_number == 0:
                            lec_number = 1
                        collect_practice(c_idx, step_number, step_title, lec_number, step_title)

            if items:
                return items

    return None


def parse_html_payload(raw_html: str) -> List[Dict[str, Any]]:
    rsc_items = parse_tuf_rsc_syllabus(raw_html)
    if rsc_items:
        return rsc_items
    m = NEXT_DATA_RE.search(raw_html)
    if m:
        payload = json.loads(m.group(1))
        return parse_json_payload(payload)
    raise ValueError(
        "Could not find Next.js App Router `sheet_syllabus` or `__NEXT_DATA__` inside the HTML snapshot. "
        "Save the sheet's JSON response from browser DevTools Network tab and pass it via --input."
    )


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow 307/308 redirects in addition to 301/302/303 (Python 3.9)."""

    http_error_307 = urllib.request.HTTPRedirectHandler.http_error_302
    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code in (307, 308):
            resolved = urllib.parse.urljoin(req.full_url, newurl)
            return urllib.request.Request(
                resolved,
                headers=dict(req.header_items()),
                method=req.get_method(),
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_public_page(url: str) -> str:
    opener = urllib.request.build_opener(_RedirectHandler())
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with opener.open(req, timeout=20) as resp:
            status = getattr(resp, "status", 200)
            final_url = resp.geturl()
            if final_url != url:
                print(f"Redirected to: {final_url}")
            body = resp.read().decode("utf-8", errors="replace")
            if status in (403, 429) or "cf-chl-" in body or "captcha" in body.lower():
                raise RuntimeError(
                    f"Blocked or gated response (HTTP {status}) from {final_url}. "
                    "Do not bypass bot checks—save the sheet data manually and use --input."
                )
            return body
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code} while fetching {url}. "
            "Save a local JSON/HTML snapshot and run with --input <file> instead."
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Network error while fetching {url}: {exc.reason}. "
            "Use --input <file> for offline extraction."
        ) from exc


def build_sheet_document(items: List[Dict[str, Any]], version: str) -> Dict[str, Any]:
    return {
        "sheet": {
            "slug": "striver-a2z",
            "name": "Striver's A2Z DSA Sheet",
            "description": (
                "Complete A to Z DSA roadmap in exact order, pairing LeetCode practice links "
                "with Take You Forward's free submission engine and YouTube editorials."
            ),
            "source_name": "TakeUForward",
            "source_url": DEFAULT_TUF_URL,
            "version": version,
            "total_problems": len(items),
        },
        "items": items,
    }


def compare_datasets(extracted: List[Dict[str, Any]], reference_path: Path) -> None:
    ref_doc = json.loads(reference_path.read_text(encoding="utf-8"))
    ref_items = ref_doc.get("items", [])

    ext_by_key = {item["canonical_key"]: item for item in extracted}
    ref_by_key = {item["canonical_key"]: item for item in ref_items}

    only_ext = sorted(set(ext_by_key) - set(ref_by_key))
    only_ref = sorted(set(ref_by_key) - set(ext_by_key))
    shared = sorted(set(ext_by_key) & set(ref_by_key))

    url_diffs = []
    for key in shared:
        for field in ("practice_url", "leetcode_url", "tuf_url", "youtube_url"):
            if ext_by_key[key].get(field) != ref_by_key[key].get(field):
                url_diffs.append((key, field, ext_by_key[key].get(field), ref_by_key[key].get(field)))

    print("\n=== Consistency Comparison ===")
    print(f"Extracted count : {len(extracted)}")
    print(f"Reference count : {len(ref_items)} ({reference_path})")
    print(f"Matched keys    : {len(shared)}")
    print(f"Only extracted  : {len(only_ext)}")
    print(f"Only reference  : {len(only_ref)}")
    print(f"Link diffs      : {len(url_diffs)}")

    if only_ext:
        print("  Sample only in extracted:", only_ext[:5])
    if only_ref:
        print("  Sample only in reference:", only_ref[:5])
    if url_diffs:
        for key, field, a, b in url_diffs[:10]:
            print(f"  Diff [{key}] {field}: extracted={a!r} vs ref={b!r}")


def print_summary(doc: Dict[str, Any]) -> None:
    items = doc["items"]
    by_platform: Dict[str, int] = {}
    by_diff: Dict[str, int] = {}
    with_yt = 0
    with_lc = 0
    with_tuf = 0

    for item in items:
        p = item["primary_platform"]
        by_platform[p] = by_platform.get(p, 0) + 1
        d = item["difficulty"]
        by_diff[d] = by_diff.get(d, 0) + 1
        if item.get("youtube_url"):
            with_yt += 1
        if item.get("leetcode_url"):
            with_lc += 1
        if item.get("tuf_url"):
            with_tuf += 1

    steps = len({i["step_number"] for i in items})
    lecs = len({(i["step_number"], i["lec_number"]) for i in items})

    print(f"Extracted {len(items)} problems across {steps} steps and {lecs} lectures.")
    print(f"Primary platforms : {by_platform}")
    print(f"Link coverage     : leetcode={with_lc}, tuf={with_tuf}, youtube={with_yt}")
    print(f"Difficulties      : {by_diff}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract Striver's free A2Z DSA Sheet into area51's versioned JSON format."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--input",
        type=Path,
        help="Path to a local saved JSON or HTML snapshot of the A2Z sheet.",
    )
    source.add_argument(
        "--fetch",
        nargs="?",
        const=DEFAULT_TUF_URL,
        help="Fetch from a public Take You Forward URL (defaults to the free A2Z sheet URL).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Output JSON path (default: {DEFAULT_OUTPUT}).",
    )
    parser.add_argument(
        "--version",
        default="v1.0",
        help="Sheet dataset version tag (default: v1.0).",
    )
    parser.add_argument(
        "--compare",
        type=Path,
        help="Optional path to another normalized JSON file to verify consistency.",
    )
    args = parser.parse_args()

    try:
        if args.input:
            if not args.input.exists():
                print(f"Error: Input file not found: {args.input}", file=sys.stderr)
                return 1
            raw = args.input.read_text(encoding="utf-8")
            if args.input.suffix.lower() == ".json":
                items = parse_json_payload(json.loads(raw))
            else:
                items = parse_html_payload(raw)
        else:
            print(f"Fetching public URL: {args.fetch}")
            raw = fetch_public_page(args.fetch)
            stripped = raw.lstrip()
            if stripped.startswith("{") or stripped.startswith("["):
                items = parse_json_payload(json.loads(raw))
            else:
                items = parse_html_payload(raw)

        doc = build_sheet_document(items, version=args.version)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote {args.output}")
        print_summary(doc)

        if args.compare:
            if not args.compare.exists():
                print(f"Error: Compare file not found: {args.compare}", file=sys.stderr)
                return 1
            compare_datasets(items, args.compare)

        return 0
    except Exception as exc:
        print(f"Extraction failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
