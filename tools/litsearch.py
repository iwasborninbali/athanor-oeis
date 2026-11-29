#!/usr/bin/env python3
"""Run a list of literature queries against open indexes and keep the search log (LITERATURE-SEARCH.md, 4.2).

usage: litsearch.py QUERIES.json OUTDIR

QUERIES.json: {"claim": "...", "queries": [{"source": SOURCE, "q": "..."}, ...]}
Sources: oeis, zbmath, arxiv, arxiv-recent (last 24 months, newest first), openalex, openalex-cites (q is a work
id W... or a DOI), crossref, mo (MathOverflow), mse (Mathematics Stack Exchange), github (repositories).

Writes OUTDIR/search-log.md (one row per query: source, the exact URL as requested, time, records returned, records
listed) and OUTDIR/hits.md (what each query listed, for screening), OUTDIR/hits.json (the same, raw).
Not covered by this tool: Google Scholar and Semantic Scholar (no open access for a script), MathSciNet (no access).
No personal data is sent: a generic client name, no e-mail, no key.
"""
import datetime, gzip, json, re, sys, time, urllib.parse, urllib.request, html, os

UA = "Mozilla/5.0 (X11; Linux x86_64) research-client"
PAUSE = {"arxiv": 3.2, "arxiv-recent": 3.2, "oeis": 1.5, "github": 7.0}


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip" or data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
    return data.decode("utf-8", "replace")


def enc(q):
    return urllib.parse.quote(q, safe="")


def s_oeis(q):
    url = "https://oeis.org/search?q=%s&fmt=json" % enc(q)
    d = json.loads(get(url))
    rows = d if isinstance(d, list) else (d or {}).get("results") or []
    hits = [{"id": "A%06d" % e["number"], "title": e.get("name", ""), "year": (e.get("created") or "")[:4]} for e in rows]
    return url, len(hits), hits


def s_zbmath(q):
    url = "https://api.zbmath.org/v1/document/_search?search_string=%s&results_per_page=25" % enc(q)
    try:
        d = json.loads(get(url))
    except urllib.error.HTTPError as e:
        if e.code == 404:  # zbMATH answers 404 when nothing matches
            return url, 0, []
        raise
    hits = []
    for r in d.get("result") or []:
        au = ", ".join(a.get("name", "") for a in (r.get("contributors") or {}).get("authors") or [])
        hits.append({"id": "Zbl " + str(r.get("identifier") or r.get("id")), "title": (r.get("title") or {}).get("title") or "",
                     "year": r.get("year") or "", "authors": au, "where": ((r.get("source") or {}).get("source") or "")})
    return url, (d.get("status") or {}).get("nr_total_results", len(hits)), hits


def _arxiv(q, recent):
    if recent:
        now = datetime.datetime.now(datetime.timezone.utc)
        lo = (now - datetime.timedelta(days=731)).strftime("%Y%m%d0000")
        q = "(%s) AND submittedDate:[%s TO %s]" % (q, lo, now.strftime("%Y%m%d2359"))
        tail = "&sortBy=submittedDate&sortOrder=descending"
    else:
        tail = "&sortBy=relevance"
    url = "http://export.arxiv.org/api/query?search_query=%s&start=0&max_results=25%s" % (enc(q), tail)
    x = get(url)
    total = int((re.search(r"<opensearch:totalResults[^>]*>(\d+)<", x) or [0, 0])[1])
    hits = []
    for e in re.findall(r"(?s)<entry>(.*?)</entry>", x):
        f = lambda tag: html.unescape(re.sub(r"\s+", " ", (re.search(r"(?s)<%s[^>]*>(.*?)</%s>" % (tag, tag), e) or ["", ""])[1])).strip()
        hits.append({"id": "arXiv:" + f("id").split("/abs/")[-1], "title": f("title"), "year": f("published")[:10],
                     "authors": ", ".join(html.unescape(a) for a in re.findall(r"<name>(.*?)</name>", e))})
    return url, total, hits


def s_arxiv(q):
    return _arxiv(q, False)


def s_arxiv_recent(q):
    return _arxiv(q, True)


def _oa(url):
    d = json.loads(get(url))
    hits = []
    for w in d.get("results") or []:
        au = ", ".join((a.get("author") or {}).get("display_name", "") for a in (w.get("authorships") or [])[:6])
        hits.append({"id": (w.get("doi") or w.get("id") or "").replace("https://doi.org/", "doi:"), "title": w.get("display_name") or "",
                     "year": w.get("publication_year") or "", "authors": au, "where": "cited by %s" % w.get("cited_by_count")})
    return url, (d.get("meta") or {}).get("count", len(hits)), hits


def s_openalex(q):
    return _oa("https://api.openalex.org/works?search=%s&per-page=25" % enc(q))


def s_openalex_cites(q):
    if not q.startswith("W"):
        d = json.loads(get("https://api.openalex.org/works/doi:%s?select=id" % enc(q.replace("doi:", ""))))
        q = d["id"].rsplit("/", 1)[-1]
        time.sleep(1.2)
    return _oa("https://api.openalex.org/works?filter=cites:%s&per-page=50&sort=publication_date:desc" % q)


def s_crossref(q):
    url = "https://api.crossref.org/works?query.bibliographic=%s&rows=20&select=DOI,title,author,issued,container-title" % enc(q)
    d = json.loads(get(url))["message"]
    hits = []
    for i in d.get("items") or []:
        au = ", ".join((a.get("family") or a.get("name") or "") for a in (i.get("author") or [])[:6])
        hits.append({"id": "doi:" + i.get("DOI", ""), "title": " ".join(i.get("title") or []), "authors": au,
                     "year": ((i.get("issued") or {}).get("date-parts") or [[""]])[0][0], "where": " ".join(i.get("container-title") or [])})
    return url, d.get("total-results", len(hits)), hits


def _se(q, site):
    url = "https://api.stackexchange.com/2.3/search/excerpts?order=desc&sort=relevance&q=%s&site=%s&pagesize=20" % (enc(q), site)
    d = json.loads(get(url))
    host = "mathoverflow.net" if site == "mathoverflow" else "math.stackexchange.com"
    hits = [{"id": "https://%s/q/%s" % (host, i.get("question_id")), "title": html.unescape(i.get("title", "")),
             "year": datetime.datetime.fromtimestamp(i.get("creation_date", 0), datetime.timezone.utc).strftime("%Y-%m-%d"), "where": i.get("item_type", "")}
            for i in d.get("items") or []]
    return url, len(hits) + (1 if d.get("has_more") else 0), hits


def s_mo(q):
    return _se(q, "mathoverflow")


def s_mse(q):
    return _se(q, "math")


def s_github(q):
    url = "https://api.github.com/search/repositories?q=%s&per_page=10" % enc(q)
    d = json.loads(get(url))
    hits = [{"id": i["html_url"], "title": (i.get("description") or "")[:160], "year": (i.get("created_at") or "")[:10]} for i in d.get("items") or []]
    return url, d.get("total_count", len(hits)), hits


SOURCES = {"oeis": s_oeis, "zbmath": s_zbmath, "arxiv": s_arxiv, "arxiv-recent": s_arxiv_recent, "openalex": s_openalex,
           "openalex-cites": s_openalex_cites, "crossref": s_crossref, "mo": s_mo, "mse": s_mse, "github": s_github}
NAMES = {"oeis": "OEIS", "zbmath": "zbMATH Open", "arxiv": "arXiv (all years)", "arxiv-recent": "arXiv (last 24 months)",
         "openalex": "OpenAlex (full text)", "openalex-cites": "OpenAlex (works citing)", "crossref": "Crossref",
         "mo": "MathOverflow", "mse": "Mathematics Stack Exchange", "github": "GitHub (repositories)"}


def main():
    spec = json.load(open(sys.argv[1]))
    out = sys.argv[2]
    os.makedirs(out, exist_ok=True)
    log, pages, raw = [], [], []
    for n, item in enumerate(spec["queries"], 1):
        src, q = item["source"], item["q"]
        when = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        try:
            url, total, hits = SOURCES[src](q)
            err = ""
        except Exception as e:  # a source that refuses is recorded, not hidden
            url, total, hits, err = "", "", [], "%s: %s" % (type(e).__name__, str(e)[:120])
        log.append("| %d | %s | `%s` | %s | %s | %s |" % (n, NAMES[src], q.replace("|", "\\|"), when, err or total, len(hits)))
        pages.append("\n### %d. %s: `%s`\n\n%s\n" % (n, NAMES[src], q, url or err))
        for h in hits:
            pages.append("- %s | %s | %s | %s | %s" % (h.get("id", ""), h.get("year", ""), (h.get("authors") or "")[:90],
                                                     re.sub(r"\s+", " ", h.get("title", ""))[:200], h.get("where", "")))
        raw.append({"n": n, "source": src, "q": q, "url": url, "when": when, "total": total, "error": err, "hits": hits})
        print("%3d %-14s %-6s %s" % (n, src, err and "ERR" or total, q[:90]), flush=True)
        time.sleep(PAUSE.get(src, 1.5))
    head = "| # | Source | Exact query | When | Records returned | Records listed |\n|---:|---|---|---|---:|---:|\n"
    open(os.path.join(out, "search-log.md"), "w").write("# Search log: %s\n\nRun by `athanor-oeis/tools/litsearch.py`; the exact request of each row is in `hits.md`.\n\n%s%s\n" % (spec["claim"], head, "\n".join(log)))
    open(os.path.join(out, "hits.md"), "w").write("# Records listed by each query: %s\n%s\n" % (spec["claim"], "\n".join(pages)))
    json.dump(raw, open(os.path.join(out, "hits.json"), "w"), indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
