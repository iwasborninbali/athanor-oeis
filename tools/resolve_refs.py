#!/usr/bin/env python3
"""Resolve the identifiers in a searcher's report (LITERATURE-SEARCH.md 5.4, first half).

usage: resolve_refs.py REPORT.md [OUT.md]

Finds arXiv numbers, DOIs, zbMATH numbers, OEIS A-numbers and URLs in the text, fetches each from its own registry
(arXiv API, Crossref, zbMATH Open, OEIS, or the page itself) and prints what the registry says: title, authors, date.
The guide then compares that with what the report claims, and reads the place of the statement in the works that
matter. A reference that does not resolve is reported as such; it is not repaired by guessing.
No personal data is sent: a generic client name, no e-mail, no key.
"""
import gzip, html, json, re, sys, time, urllib.parse, urllib.request

UA = "Mozilla/5.0 (X11; Linux x86_64) research-client"


def get(url, limit=400000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=45) as r:
        data = r.read(limit)
        if r.headers.get("Content-Encoding") == "gzip" or data[:2] == b"\x1f\x8b":
            try:
                data = gzip.decompress(data)
            except Exception:
                data = gzip.GzipFile(fileobj=__import__("io").BytesIO(data)).read(limit)
        return r.status, r.headers.get("Content-Type", ""), data.decode("utf-8", "replace")


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(s or "")).strip()


def arxiv(ids):
    out = {}
    ids = sorted(ids)
    for i in range(0, len(ids), 20):
        chunk = ids[i:i + 20]
        try:
            _, _, x = get("http://export.arxiv.org/api/query?id_list=%s&max_results=%d" % (",".join(chunk), len(chunk)))
        except Exception as e:
            for c in chunk:
                out[c] = "NOT RESOLVED (%s)" % type(e).__name__
            continue
        for e in re.findall(r"(?s)<entry>(.*?)</entry>", x):
            f = lambda tag: clean((re.search(r"(?s)<%s[^>]*>(.*?)</%s>" % (tag, tag), e) or ["", ""])[1])
            aid = re.sub(r"v\d+$", "", f("id").split("/abs/")[-1])
            au = ", ".join(clean(a) for a in re.findall(r"<name>(.*?)</name>", e))
            out[aid] = "%s | %s | first version %s" % (f("title"), au[:120], f("published")[:10]) if f("title") and f("title") != "Error" else "NOT RESOLVED (arXiv returns an error)"
        for c in chunk:
            out.setdefault(c, "NOT RESOLVED (no such arXiv number)")
        time.sleep(3.2)
    return out


def doi(d):
    try:
        _, _, x = get("https://api.crossref.org/works/" + urllib.parse.quote(d, safe="/"))
        m = json.loads(x)["message"]
        au = ", ".join((a.get("family") or a.get("name") or "") for a in (m.get("author") or [])[:8])
        yr = ((m.get("issued") or {}).get("date-parts") or [[""]])[0][0]
        return "%s | %s | %s %s" % (clean(" ".join(m.get("title") or [])), au, clean(" ".join(m.get("container-title") or [])), yr)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return "NOT RESOLVED (Crossref: HTTP %s)" % e.code
    except Exception as e:
        return "NOT RESOLVED (%s)" % type(e).__name__
    try:  # not a Crossref DOI (DataCite: arXiv, Zenodo): ask doi.org where it leads
        req = urllib.request.Request("https://doi.org/api/handles/" + urllib.parse.quote(d, safe="/"), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=45) as r:
            h = json.load(r)
        url = next((v["data"]["value"] for v in h.get("values", []) if v.get("type") == "URL"), "")
        return "registered, leads to %s (title not checked)" % url if url else "NOT RESOLVED (no URL behind the DOI)"
    except Exception as e:
        return "NOT RESOLVED (doi.org: %s)" % type(e).__name__


def zbl(z):
    try:
        _, _, x = get("https://api.zbmath.org/v1/document/_search?search_string=an%3A" + urllib.parse.quote(z) + "&results_per_page=1")
        r = (json.loads(x).get("result") or [None])[0]
        if not r:
            return "NOT RESOLVED (zbMATH: nothing under this number)"
        au = ", ".join(a.get("name", "") for a in (r.get("contributors") or {}).get("authors") or [])
        return "%s | %s | %s" % (clean((r.get("title") or {}).get("title")), au, clean((r.get("source") or {}).get("source")))
    except Exception as e:
        return "NOT RESOLVED (%s)" % type(e).__name__


def oeis(a):
    try:
        _, _, x = get("https://oeis.org/search?q=id:%s&fmt=text" % a)
        m = re.search(r"(?m)^%N \S+ (.*)$", x)
        return clean(m.group(1))[:200] if m else "NOT RESOLVED (no such entry)"
    except Exception as e:
        return "NOT RESOLVED (%s)" % type(e).__name__


def page(u):
    try:
        st, ct, x = get(u, 200000)
        if "html" in ct:
            m = re.search(r"(?is)<title[^>]*>(.*?)</title>", x)
            return "HTTP %s | %s" % (st, clean(m.group(1))[:160] if m else "(no title)")
        return "HTTP %s | %s" % (st, ct)
    except urllib.error.HTTPError as e:
        return "NOT RESOLVED (HTTP %s)" % e.code
    except Exception as e:
        return "NOT RESOLVED (%s)" % type(e).__name__


def main():
    text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
    ax = set(re.findall(r"(?i)arxiv(?:\.org/(?:abs|pdf)/|:\s*)((?:\d{4}\.\d{4,5})|(?:[a-z\-]+(?:\.[A-Z]{2})?/\d{7}))", text))
    dois = set(d.rstrip(".,;)]>*_`") for d in re.findall(r"\b(10\.\d{4,9}/[^\s\"<>|)\]]+)", text))
    dois = set(d for d in dois if not d.lower().startswith("10.48550/arxiv"))
    zbls = set(re.findall(r"Zbl[: ]\s*(\d{4}\.\d{5})", text))
    anums = set(re.findall(r"\bA\d{6}\b", text))
    urls = set(u.rstrip(".,;)]>*_`") for u in re.findall(r"https?://[^\s\"<>|)\]]+", text))
    urls = set(u for u in urls if not re.search(r"arxiv\.org|doi\.org|oeis\.org/A\d{6}$|zbmath\.org|google\.com/s2/favicons", u))
    rows = []
    for k, v in sorted(arxiv(ax).items()):
        rows.append(("arXiv:" + k, v))
    for d in sorted(dois):
        rows.append(("doi:" + d, doi(d)))
        time.sleep(1.0)
    for z in sorted(zbls):
        rows.append(("Zbl " + z, zbl(z)))
        time.sleep(1.0)
    for a in sorted(anums):
        rows.append((a, oeis(a)))
        time.sleep(1.2)
    for u in sorted(urls):
        rows.append((u, page(u)))
        time.sleep(1.0)
    bad = [r for r in rows if "NOT RESOLVED" in r[1]]
    lines = ["# Identifiers in %s, as their registries give them" % sys.argv[1].rsplit("/", 1)[-1], "",
             "%d identifiers, %d not resolved." % (len(rows), len(bad)), "", "| Identifier | What its registry says |", "|---|---|"]
    lines += ["| %s | %s |" % (k, v.replace("|", "\\|")) for k, v in rows]
    out = "\n".join(lines) + "\n"
    if len(sys.argv) > 2:
        open(sys.argv[2], "w").write(out)
    print(out)


if __name__ == "__main__":
    main()
