#!/usr/bin/env python3
# Build an EPUB from dbt docs markdown, grouped by folders, with:
# - Title page ("dbt documentation")
# - Global TOC page linking to each chapter intro
# - Per-chapter intro pages listing their subsections
# Usage:
#   pip install ebooklib markdown python-frontmatter pyyaml
#   python dbt_docs_epub.py --root docs.getdbt.com/website/docs --out dbt-docs.epub

import argparse, os, re, html as htmlmod
from pathlib import Path
from collections import defaultdict

import yaml
import frontmatter
import markdown
from ebooklib import epub

IMG_MIME = {
    ".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".gif":"image/gif",
    ".svg":"image/svg+xml",".webp":"image/webp",".bmp":"image/bmp"
}

# ---------- helpers ----------
def nicify(name: str) -> str:
    base = re.sub(r"\.md$", "", name)
    base = re.sub(r"[-_]+", " ", base).strip()
    return base.title() if base else "Untitled"

def slug(s: str) -> str:
    t = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return t or "section"

def html_from_md(md_text: str) -> str:
    return markdown.markdown(md_text or "", extensions=["fenced_code","tables"])

def ensure_nonempty_html(html: str, title: str) -> str:
    html = (html or "").strip()
    if html:
        return html
    return f"<h1>{htmlmod.escape(title)}</h1><p></p>"

def load_fm(md_path: Path):
    meta = {"title":None,"description":None,"id":None,"pagination_next":None}
    try:
        post = frontmatter.load(md_path)
        body = post.content
        for k in meta:
            if k in post.metadata:
                meta[k] = post.metadata[k]
    except Exception:
        body = md_path.read_text(encoding="utf-8", errors="ignore")
    if not meta["title"]:
        meta["title"] = nicify(md_path.name)
    if not meta["id"]:
        meta["id"] = re.sub(r"\.md$","", md_path.name)
    return meta, body

def collect_markdown(root: Path):
    return sorted(root.rglob("*.md"), key=lambda p: p.as_posix())

def all_dirs_for(md_paths, root: Path):
    s = {Path(".")}
    for p in md_paths:
        cur = p.relative_to(root).parent
        while True:
            s.add(cur)
            if cur == Path("."):
                break
            cur = cur.parent
    return sorted(s, key=lambda d: d.as_posix())

def read_category_meta(dir_abs: Path):
    for fname in ("_category.yaml","_category.yml","_category_.yaml","_category_.yml"):
        f = dir_abs / fname
        if f.exists():
            try:
                data = yaml.safe_load(f.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {"label": data.get("label"), "position": data.get("position")}
            except Exception:
                pass
    return {"label": None, "position": None}

def to_rel_md_from_pagnext(pagnext: str) -> Path | None:
    if not pagnext:
        return None
    v = str(pagnext).strip().lstrip("/")
    if not v:
        return None
    if v.startswith("docs/"):
        v = v[len("docs/"):]
    return Path(v + ".md")

def relpath_from_a_to_b(a_rel_xhtml: Path, b_rel_xhtml: Path) -> str:
    return Path(os.path.relpath(b_rel_xhtml, start=a_rel_xhtml.parent)).as_posix()

def rewrite_internal_links(html: str, cur_rel_md: Path, md_to_xhtml: dict, slug_to_relmd: dict) -> str:
    def repl(m):
        href = m.group(1)
        t = href.strip()
        if t.startswith("#"):
            return m.group(0)
        t2 = t.lstrip("/")
        if t2.startswith("docs/"):
            rel_md = slug_to_relmd.get(t2)
            if rel_md is None:
                return m.group(0)
            dest_xhtml = md_to_xhtml.get(rel_md)
            if dest_xhtml is None:
                return m.group(0)
            cur_xhtml = md_to_xhtml[cur_rel_md]
            return f'href="{relpath_from_a_to_b(cur_xhtml, dest_xhtml)}"'
        return m.group(0)
    return re.sub(r'href="([^"]+)"', repl, html)

def numeric_key(path: Path):
    name = path.name
    m = re.search(r'(^\d+)|-(\d+)-', name)
    n = int(m.group(1) or m.group(2)) if m else 10**9
    return (n, name.lower())

def order_within_dir(files_rel, next_map):
    files_set = set(files_rel)
    fwd = {f:n for f,n in next_map.items() if f in files_set and n in files_set}
    rev = {n:f for f,n in fwd.items()}

    heads = [f for f in files_rel if f not in rev]
    ordered, seen = [], set()
    for h in heads:
        cur = h
        walked = False
        while cur and cur not in seen:
            ordered.append(cur); seen.add(cur); walked = True
            cur = fwd.get(cur)
        if not walked and h not in seen:
            ordered.append(h); seen.add(h)

    tail = [f for f in files_rel if f not in seen]
    tail.sort(key=numeric_key)
    ordered.extend(tail)
    return ordered

# ---------- main ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="Path to website/docs")
    ap.add_argument("--out", required=True, help="Output .epub filename")
    ap.add_argument("--book-title", default="dbt Docs (current)")
    ap.add_argument("--book-author", default="dbt Labs")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if not root.exists():
        raise SystemExit(f"Not found: {root}")

    md_paths = collect_markdown(root)
    if not md_paths:
        raise SystemExit("No .md files found under --root")

    all_dirs = all_dirs_for(md_paths, root)

    # Files per directory
    files_in_dir = defaultdict(list)
    for p in md_paths:
        files_in_dir[p.relative_to(root).parent].append(p)

    # Directory labels and positions
    dir_meta = {}
    for d in all_dirs:
        absd = (root / d) if d != Path(".") else root
        meta = read_category_meta(absd)
        label = meta["label"] or ("Docs" if d==Path(".") else nicify(d.name))
        dir_meta[d] = {"label": label, "position": meta["position"]}

    # Front matter and bodies
    meta_for_rel, body_for_rel, slug_to_relmd = {}, {}, {}
    for p in md_paths:
        rel = p.relative_to(root)
        meta, body = load_fm(p)
        meta_for_rel[rel] = meta
        body_for_rel[rel] = body
        slug_to_relmd[f"docs/{rel.with_suffix('').as_posix()}"] = rel

    # Pagination graph
    next_map_rel = {}
    for rel, meta in meta_for_rel.items():
        tgt = to_rel_md_from_pagnext(meta.get("pagination_next"))
        if tgt is not None:
            next_map_rel[rel] = tgt

    # Order files per directory  <-- fixed line below
    for d, files in list(files_in_dir.items()):
        rels = [p.relative_to(root) for p in files]
        ordered = order_within_dir(rels, next_map_rel)
        files_in_dir[d] = [root / r for r in ordered]

    # Book
    book = epub.EpubBook()
    book.set_title(args.book_title)
    book.add_author(args.book_author)

    style = epub.EpubItem(
        uid="style", file_name="style/style.css", media_type="text/css",
        content=b"body{font-family:serif} h1{margin:0.2em 0 0.4em} h2{margin:0.2em 0 0.6em} p.lead{font-size:1.05em;opacity:.85}"
    )
    book.add_item(style)

    # Create chapter shells for every md
    chapter_for_rel, md_to_xhtml = {}, {}
    for rel, meta in meta_for_rel.items():
        xhtml_name = rel.with_suffix(".xhtml").as_posix()
        chap = epub.EpubHtml(title=meta["title"], file_name=xhtml_name, uid=meta.get("id") or rel.as_posix())
        chap.add_item(style)
        book.add_item(chap)
        chapter_for_rel[rel] = chap
        md_to_xhtml[rel] = Path(xhtml_name)

    # Directory helpers
    def child_dirs_of(rel_dir: Path):
        kids = [d for d in all_dirs if d.parent == rel_dir and d != rel_dir]
        def key(d):
            pos = dir_meta[d].get("position")
            pos_key = pos if isinstance(pos,(int,float)) else 10**9
            return (pos_key, dir_meta[d]["label"].lower())
        return sorted(kids, key=key)

    def files_under_dir(rel_dir: Path):
        out = []
        for p_abs in files_in_dir.get(rel_dir, []):
            out.append(p_abs.relative_to(root))
        for d in child_dirs_of(rel_dir):
            out.extend(files_under_dir(d))
        return out

    # Top-level chapters = immediate children of root
    top_dirs = child_dirs_of(Path("."))
    chapter_intro_pages = []        # (dir_rel, intro_epub, chapter_num)
    chapter_item_index = {}         # rel_md -> (chapter_num, item_num, chapter_label)

    for i, d in enumerate(top_dirs, start=1):
        chapter_label = dir_meta[d]["label"]
        files_list = files_under_dir(d)
        if not files_list:
            continue

        for j, rel in enumerate(files_list, start=1):
            chapter_item_index[rel] = (i, j, chapter_label)

        intro = epub.EpubHtml(
            title=f"{i}. {chapter_label}",
            file_name=f"__chapters/{i:02d}-{slug(chapter_label)}.xhtml",
            uid=f"chapter-{i}-{slug(chapter_label)}"
        )
        intro.add_item(style)

        ol_items = []
        for j, rel in enumerate(files_list, start=1):
            dest = md_to_xhtml[rel]
            href = relpath_from_a_to_b(Path(intro.file_name), dest)
            title = meta_for_rel[rel]["title"]
            ol_items.append(f'<li><a href="{href}">{j}. {htmlmod.escape(title)}</a></li>')
        intro_html = f"<h1>{i}. {htmlmod.escape(chapter_label)}</h1><ol>" + "".join(ol_items) + "</ol>"
        intro.set_content(intro_html.encode("utf-8"))

        book.add_item(intro)
        chapter_intro_pages.append((d, intro, i))

    # Title page
    title_page = epub.EpubHtml(
        title="dbt documentation",
        file_name="__chapters/00-title.xhtml",
        uid="title-page"
    )
    title_page.add_item(style)
    title_page.set_content(b"<h1>dbt documentation</h1>")
    book.add_item(title_page)

    # Global TOC page linking to each chapter intro
    toc_page = epub.EpubHtml(
        title="TOC",
        file_name="__chapters/01-contents.xhtml",
        uid="global-toc"
    )
    toc_page.add_item(style)
    li = []
    for (_d, intro, i) in chapter_intro_pages:
        href = relpath_from_a_to_b(Path(toc_page.file_name), Path(intro.file_name))
        label = intro.title
        li.append(f'<li><a href="{href}">{htmlmod.escape(label)}</a></li>')
    toc_page.set_content(f"<h1>TOC</h1><ol>{''.join(li)}</ol>".encode("utf-8"))
    book.add_item(toc_page)

    # Fill md chapters with numbered headers
    empty_rel_paths = []
    for rel, chap in chapter_for_rel.items():
        meta = meta_for_rel[rel]
        body_md = body_for_rel[rel]
        raw_html = html_from_md(body_md)
        html = ensure_nonempty_html(raw_html, meta["title"])

        if rel in chapter_item_index:
            ch_num, item_num, ch_label = chapter_item_index[rel]
            line1 = f"<h1>{ch_num}.{htmlmod.escape(ch_label)}</h1>"
            line2 = f"<h2>{item_num}. {htmlmod.escape(meta['title'])}</h2>"
            header = line1 + line2
        else:
            header = f"<h1>{htmlmod.escape(meta['title'])}</h1>"

        if meta.get("description"):
            header += f"<p class='lead'>{htmlmod.escape(meta['description'])}</p>"

        html = header + rewrite_internal_links(html, rel, md_to_xhtml, slug_to_relmd)

        if not raw_html.strip():
            empty_rel_paths.append(rel.as_posix())
        chap.set_content(html.encode("utf-8"))

    if empty_rel_paths:
        print(f"Injected placeholder content for {len(empty_rel_paths)} empty files")

    # Include images/assets
    for ext, mime in IMG_MIME.items():
        for img in root.rglob(f"*{ext}"):
            rel = img.relative_to(root).as_posix()
            try:
                data = img.read_bytes()
            except Exception:
                continue
            book.add_item(epub.EpubItem(file_name=rel, media_type=mime, content=data))

    # EPUB nav: show global TOC first, then each chapter intro
    book.toc = [toc_page] + [intro for (_d, intro, _i) in chapter_intro_pages]

    # Reading order: title page -> global TOC -> each chapter intro -> their sections
    spine = ["nav", title_page, toc_page]
    for d, intro, _n in chapter_intro_pages:
        spine.append(intro)
        for rel in files_under_dir(d):
            spine.append(chapter_for_rel[rel])
    book.spine = spine

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    epub.write_epub(args.out, book)

if __name__ == "__main__":
    main()
