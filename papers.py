#!/usr/bin/env python3
"""papers: find, rank, expand and read research papers from the command line.

Search all configured indexes together, then read a result by identifier.
Optional keys: OPENALEX_API_KEY and S2_API_KEY.

  papers search "title or topic" [-n 20]
  papers text ID|URL|FILE|MD5 [-o DIR]
  papers get ID
  papers cites ID [-q words]
  papers refs ID
  papers related ID

ID is a DOI (10.x/...), an arXiv id (2303.03401), an OpenAlex id (W123...),
or a doi.org / arxiv.org / openalex.org URL.
"""
import hashlib
import tempfile
from http.client import HTTPException
import argparse, gzip, io, json, os, re, shutil, subprocess, sys, tarfile, time
import urllib.error, urllib.parse, urllib.request
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import xml.etree.ElementTree as ET

UA = {"User-Agent": "papers-cli/0.1"}
OA = "https://api.openalex.org"
S2 = "https://api.semanticscholar.org/graph/v1"
SEL = "id,doi,display_name,publication_year,cited_by_count,authorships,primary_location,open_access,type"


def fetch(url, headers=None, tries=6, raw=False, fatal=True, timeout=60):
    h = {**UA, **(headers or {})}
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                body = r.read()
                return body if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < tries - 1:
                time.sleep(3 * (i + 1))
                continue
            if e.code == 404 or not fatal:
                print(f"{urllib.parse.urlsplit(url).hostname}: HTTP {e.code}", file=sys.stderr)
                return None
            sys.exit(f"{url.split('?')[0]}: HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError) as exc:
            if not fatal:
                print(f"{urllib.parse.urlsplit(url).hostname}: {exc}", file=sys.stderr)
                return None
            sys.exit(f"{url.split('?')[0]}: {exc}")


def oa(path, **params):
    if os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    return fetch(f"{OA}{path}?{urllib.parse.urlencode(params)}")


def s2(path, optional=False, **params):
    key = os.environ.get("S2_API_KEY")
    return fetch(f"{S2}{path}?{urllib.parse.urlencode(params)}", {"x-api-key": key} if key else None, tries=1 if optional else 3, fatal=not optional)


def norm_id(s):
    s = s.strip()
    s = re.sub(r"^https?://(dx\.)?doi\.org/", "", s)
    s = re.sub(r"^https?://openalex\.org/", "", s)
    m = re.match(r"^(?:https?://arxiv\.org/(?:abs|pdf|html)/|arxiv:)?(\d{4}\.\d{4,5})(v\d+)?(\.pdf)?$", s, re.I)
    if m:
        return "arxiv", m.group(1) + (m.group(2) or "")
    if re.match(r"^W\d+$", s):
        return "openalex", s
    if s.lower().startswith("10."):
        return "doi", s
    sys.exit(f"not an identifier I know: {s}")


def oa_work(ident):
    kind, v = norm_id(ident)
    if kind == "arxiv":
        v, kind = f"10.48550/arXiv.{v}", "doi"
    return oa(f"/works/{'doi:' + v if kind == 'doi' else v}")


def line(w):
    authors = [a["author"]["display_name"] for a in w.get("authorships", [])]
    who = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
    src = ((w.get("primary_location") or {}).get("source") or {}).get("display_name") or ""
    oaurl = (w.get("open_access") or {}).get("oa_url") or ""
    doi = (w.get("doi") or "").replace("https://doi.org/", "")
    return (f"{w.get('publication_year')}  cited {w.get('cited_by_count')}  {w['display_name']}\n"
            f"      {who} | {src} | {doi or w['id'].split('/')[-1]}" + (f"\n      open: {oaurl}" if oaurl else ""))


@dataclass
class Hit:
    title: str
    doi: str = ""
    year: object = None
    other_id: str = ""
    authors: str = ""
    copies: str = ""
    citations: object = None


def as_list(value):
    if isinstance(value, list):
        return value
    return [value] if value else []


def search_index(source, a):
    def request(base, params, headers=None, raw=False):
        url = base + "?" + urllib.parse.urlencode(params)
        result = fetch(url, headers=headers, raw=raw, tries=1, timeout=10)
        if result is None:
            raise ValueError("no response data")
        return result

    n = min(a.n, 100)
    if source.startswith("OpenAlex"):
        params = {"per-page": min(n, 50), "select": SEL}
        params["search.semantic" if source.endswith("semantic") else "search"] = a.query
        filters = []
        if a.since:
            filters.append(f"from_publication_date:{a.since}-01-01")
        if a.oa:
            filters.append("is_oa:true")
        if filters:
            params["filter"] = ",".join(filters)
        if os.getenv("OPENALEX_API_KEY"):
            params["api_key"] = os.environ["OPENALEX_API_KEY"]
        for w in request(OA + "/works", params)["results"]:
            yield Hit(w["display_name"], w.get("doi"), w.get("publication_year"), w["id"],
                      ", ".join(x["author"]["display_name"] for x in w["authorships"][:3]),
                      (w.get("open_access") or {}).get("oa_url"), w.get("cited_by_count"))
    elif source == "Crossref":
        for w in request("https://api.crossref.org/works", {"query.bibliographic": a.query, "rows": n})["message"]["items"]:
            dates = (w.get("issued", {}).get("date-parts") or [[]])[0]
            yield Hit(" ".join(w.get("title") or []), w.get("DOI"), next(iter(dates), None),
                      authors=", ".join(x.get("family", "") for x in w.get("author", [])[:3]),
                      citations=w.get("is-referenced-by-count"))
    elif source == "Semantic Scholar":
        params = {"query": a.query, "limit": n, "fields": "title,year,authors,citationCount,externalIds,openAccessPdf"}
        headers = {"x-api-key": os.environ["S2_API_KEY"]} if os.getenv("S2_API_KEY") else {}
        for w in request(S2 + "/paper/search", params, headers)["data"]:
            ids = w.get("externalIds") or {}
            yield Hit(w["title"], ids.get("DOI"), w.get("year"), ids.get("ArXiv") or "https://www.semanticscholar.org/paper/" + w["paperId"],
                      ", ".join(x["name"] for x in w["authors"][:3]), (w.get("openAccessPdf") or {}).get("url"), w.get("citationCount"))
    elif source == "zbMATH":
        params = {"search_string": a.query, "results_per_page": n}
        for w in request("https://api.zbmath.org/v1/document/_search", params)["result"]:
            doi = next((x["identifier"] for x in w.get("links", []) if x.get("type") == "doi"), "")
            yield Hit((w.get("title") or {}).get("title"), doi, w.get("year"), "https://zbmath.org/" + str(w["identifier"]),
                      ", ".join(x["name"] for x in w["contributors"]["authors"][:3]))
    elif source == "CORE":
        for w in request("https://api.core.ac.uk/v3/search/works/", {"q": a.query, "limit": n})["results"]:
            yield Hit(w.get("title"), w.get("doi"), w.get("yearPublished"), f"https://core.ac.uk/works/{w['id']}",
                      copies=w.get("downloadUrl"))
    elif source == "Europe PMC":
        params = {"query": a.query, "pageSize": n, "format": "json"}
        for w in request("https://www.ebi.ac.uk/europepmc/webservices/rest/search", params)["resultList"]["result"]:
            yield Hit(w.get("title"), w.get("doi"), w.get("pubYear"), f"https://europepmc.org/article/{w['source']}/{w['id']}",
                      w.get("authorString", ""), citations=w.get("citedByCount"))
    elif source == "DBLP":
        params = {"q": a.query, "format": "json", "h": n}
        hits = request("https://dblp.org/search/publ/api", params)["result"]["hits"]
        for item in as_list(hits.get("hit")):
            w = item["info"]
            yield Hit(w.get("title"), w.get("doi"), w.get("year"), w.get("url"))
    elif source == "OpenAIRE":
        params = {"keywords": a.query, "format": "json", "size": n}
        results = request("https://api.openaire.eu/search/publications", params)["response"]["results"] or {}
        for item in as_list(results.get("result")):
            w = item["metadata"]["oaf:entity"]["oaf:result"]
            titles = as_list(w.get("title"))
            title = next((t["$"] for t in titles if t.get("@classid") == "main title"), "")
            doi = next((pid["$"] for pid in as_list(w.get("pid")) if pid.get("@classid") == "doi"), "")
            date = (w.get("dateofacceptance") or {}).get("$", "")
            ident = item["header"]["dri:objIdentifier"]["$"]
            yield Hit(title or (titles[0]["$"] if titles else ""), doi, date[:4],
                      "https://explore.openaire.eu/search/publication?articleId=" + urllib.parse.quote(ident),
                      ", ".join(a.get("$", "") for a in as_list(w.get("creator"))[:3]))
    elif source == "arXiv":
        params = {"search_query": " AND ".join("all:" + word for word in a.query.split()), "max_results": n}
        root = ET.fromstring(request("https://export.arxiv.org/api/query", params, raw=True))
        for entry in root.findall("{*}entry"):
            ident = entry.findtext("{*}id") or ""
            yield Hit(" ".join((entry.findtext("{*}title") or "").split()), entry.findtext("{*}doi"),
                      (entry.findtext("{*}published") or "")[:4], ident, copies=ident.replace("/abs/", "/pdf/"))


def cmd_search(a):
    sources = ["OpenAlex keyword", "OpenAlex semantic", "Crossref", "Semantic Scholar", "zbMATH", "CORE", "Europe PMC", "arXiv", "OpenAIRE", "DBLP"]
    legacy = {"crossref": "Crossref", "zb": "zbMATH", "s2": "Semantic Scholar"}
    if a.cmd in legacy:
        sources = [legacy[a.cmd]]
    if a.n < 1:
        sys.exit("Result count must be positive.")
    groups = {}
    answered = 0
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        requests = {s: pool.submit(list, search_index(s, a)) for s in sources}
        for source, future in requests.items():
            try:
                hits = future.result()
            except (SystemExit, OSError, HTTPException, ValueError, TypeError, LookupError, AttributeError, ET.ParseError) as exc:
                print(f"{source} unavailable: {exc}", file=sys.stderr)
                continue
            answered += 1
            for rank, hit in enumerate(hits, 1):
                if not hit.title or (a.since and (not str(hit.year).isdigit() or int(hit.year) < a.since)) or (a.oa and not hit.copies):
                    continue
                doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", hit.doi or "", flags=re.I).casefold()
                title = " ".join(re.findall(r"\w+", hit.title.casefold()))
                key = ("doi", doi) if doi else ("title", title, str(hit.year or ""))
                group = groups.setdefault(key, {"hit": hit, "ranks": {}, "links": []})
                group["ranks"].setdefault(source, rank)
                if hit.copies and hit.copies not in group["links"]:
                    group["links"].append(hit.copies)
    if not answered:
        sys.exit("All search sources were unavailable.")
    # Attach records without a DOI only when title and year identify one DOI.
    by_title = {}
    for key, group in groups.items():
        if key[0] == "doi":
            hit = group["hit"]
            title = " ".join(re.findall(r"\w+", hit.title.casefold()))
            by_title.setdefault(("title", title, str(hit.year or "")), []).append(group)
    for key, matches in by_title.items():
        if len(matches) != 1 or key not in groups or not key[2]:
            continue
        extra = groups.pop(key)
        target = matches[0]
        for source, rank in extra["ranks"].items():
            target["ranks"][source] = min(target["ranks"].get(source, rank), rank)
        target["links"].extend(link for link in extra["links"] if link not in target["links"])

    def priority(group):
        ranks = group["ranks"].values()
        exact = group["hit"].title.strip().casefold() == a.query.strip().casefold()
        return (not exact, -sum(1 / (5 + rank) for rank in ranks), min(ranks))
    ranked = sorted(groups.values(), key=priority)[:a.n]
    print(f"{len(ranked)} results ({answered}/{len(sources)} searches answered)")
    for group in ranked:
        hit = group["hit"]
        print(f"{hit.year or '?'}  {hit.title}")
        details = [hit.authors, hit.doi or hit.other_id, ", ".join(group["ranks"])]
        if hit.citations is not None:
            details.append(f"cited {hit.citations}")
        print("    " + " | ".join(str(x) for x in details if x))
        for link in group["links"]:
            print("    " + link)


def cmd_get(a):
    w = oa_work(a.id)
    if w:
        print(line(w))
        inv = w.get("abstract_inverted_index")
        if inv:
            words = sorted((p, t) for t, ps in inv.items() for p in ps)
            print("\nAbstract:", " ".join(t for _, t in words))
        print("\nCopies (OpenAlex):")
        for l in w.get("locations", []):
            print(f"  {'OPEN ' if l.get('is_oa') else 'closed'} {l.get('version') or '':17} "
                  f"{l.get('pdf_url') or l.get('landing_page_url')}")
    kind, v = norm_id(a.id)
    key = {"doi": f"DOI:{v}", "arxiv": f"ARXIV:{v}"}.get(kind)
    if key:
        p = s2(f"/paper/{key}", optional=True, fields="title,externalIds,openAccessPdf,citationCount")
        if p:
            pdf = (p.get("openAccessPdf") or {}).get("url")
            print(f"\nSemantic Scholar: {p['title']} | cited {p['citationCount']} | open PDF: {pdf or 'none'}"
                  + (f" | arXiv {p['externalIds']['ArXiv']}" if (p.get("externalIds") or {}).get("ArXiv") else ""))
    if not w and not key:
        print("not found")


def cmd_graph(a, rel):
    w = oa_work(a.id)
    if not w:
        sys.exit("not in OpenAlex; try: papers search / papers related")
    wid = w["id"].split("/")[-1]
    if rel == "cites":
        order = {"search": a.q} if a.q else {"sort": "cited_by_count:desc"}  # with -q: best matches first
        r = oa("/works", filter=f"cites:{wid}", **order, **{"per-page": a.n, "select": SEL})
        print(f"# {r['meta']['count']} works cite: {w['display_name']}")
        works = r["results"]
    else:
        ids = [x.split("/")[-1] for x in w.get("referenced_works", [])]
        works = []
        for i in range(0, len(ids), 50):
            works += oa("/works", filter="openalex:" + "|".join(ids[i:i + 50]), **{"per-page": 50, "select": SEL})["results"]
        works.sort(key=lambda x: -(x.get("cited_by_count") or 0))
        print(f"# {w['display_name']} cites {len(ids)} works ({len(works)} found)")
    for x in works:
        print(line(x))


def cmd_related(a):
    kind, v = norm_id(a.id)
    key = {"doi": f"DOI:{v}", "arxiv": f"ARXIV:{v}"}.get(kind) or sys.exit("give a DOI or arXiv id")
    headers = {"x-api-key": os.environ["S2_API_KEY"]} if os.environ.get("S2_API_KEY") else {}
    r = fetch(f"https://api.semanticscholar.org/recommendations/v1/papers/forpaper/{key}?" +
              urllib.parse.urlencode({"limit": a.n, "fields": "title,year,citationCount,externalIds"}), headers=headers, tries=3)
    if r is not None and not r.get("recommendedPapers"):
        print("Semantic Scholar returned no recommendations.")
    for p in (r or {}).get("recommendedPapers", []):
        print(f"{p['year']}  cited {p['citationCount']}  {p['title']}  | {(p.get('externalIds') or {}).get('DOI', '')}")


class PaperLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        target = attrs.get({"embed": "src", "iframe": "src", "object": "data", "a": "href"}.get(tag))
        if target and (tag != "a" or urllib.parse.urlsplit(target).path.lower().endswith(".pdf")):
            self.links.append(target)


def scihub_text(ident, out):
    kind, doi = norm_id(ident)
    if kind != "doi" or not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        sys.exit("Sci-Hub lookup requires a DOI or doi.org URL")
    base = os.environ.get("SCI_HUB_BASE_URL", "https://sci-hub.ru").rstrip("/")
    lookup = base + "/" + urllib.parse.quote(doi, safe="/")
    if urllib.parse.urlsplit(lookup).scheme not in ("http", "https"):
        sys.exit("SCI_HUB_BASE_URL requires an HTTP or HTTPS address")
    print(f"Sci-Hub lookup: {lookup}", flush=True)
    try:
        with urllib.request.urlopen(urllib.request.Request(lookup, headers=UA), timeout=30) as response:
            page = response.geturl()
            body = response.read()
    except (OSError, ValueError) as exc:
        sys.exit(f"Sci-Hub lookup failed: {exc}")
    source = page
    if not body.startswith(b"%PDF-"):
        parser = PaperLinks()
        parser.feed(body.decode("utf-8", errors="replace"))
        for link in dict.fromkeys(parser.links):
            source = urllib.parse.urljoin(page, link)
            if urllib.parse.urlsplit(source).scheme not in ("http", "https"):
                continue
            try:
                body = fetch(source, headers={"Referer": page}, tries=1, raw=True, fatal=False)
            except (OSError, ValueError):
                continue
            if body and body.startswith(b"%PDF-"):
                break
        else:
            sys.exit(f"Sci-Hub returned no downloadable PDF. Open {lookup} to check availability or complete verification.")
    path = os.path.join(out, "paper.pdf")
    with open(path, "wb") as pdf:
        pdf.write(body)
    print(f"Sci-Hub PDF: {source}")
    return pdf_to_text(path, out)


def archive_md5(value):
    if re.fullmatch(r"[0-9a-fA-F]{32}", value):
        return value.lower()
    url = urllib.parse.urlsplit(value)
    host = (url.hostname or "").lower().removeprefix("www.")
    if host.startswith(("annas-archive.", "annasarchive.")):
        match = re.fullmatch(r"/md5/([0-9a-fA-F]{32})/?", url.path)
        if match:
            return match[1].lower()
    return None


class InvalidPDF(ValueError):
    pass


def download_pdf(url, out, *, expected_md5=None):
    """Keep the previous PDF intact until the complete download is verified."""
    request = urllib.request.Request(url, headers=UA)
    digest = hashlib.md5(usedforsecurity=False) if expected_md5 else None
    with urllib.request.urlopen(request, timeout=60) as response:
        header = response.read(5)
        if header != b"%PDF-":
            raise InvalidPDF("the server returned a different file type")
        path = os.path.join(out, (expected_md5 or "paper") + ".pdf")
        temp = tempfile.NamedTemporaryFile(dir=out, delete=False)
        try:
            with temp:
                block = header
                while block:
                    temp.write(block)
                    if digest is not None:
                        digest.update(block)
                    block = response.read(128 * 1024)
                length = response.headers.get("Content-Length")
                if length is not None and temp.tell() != int(length):
                    raise InvalidPDF("the download was incomplete")
            if digest is not None and digest.hexdigest() != expected_md5:
                raise InvalidPDF("the file did not match the requested MD5")
            os.replace(temp.name, path)
        finally:
            if os.path.exists(temp.name):
                os.unlink(temp.name)
    return path


def anna_text(md5, out):
    key = os.environ.get("ANNAS_ARCHIVE_KEY")
    if not key:
        sys.exit("Anna's Archive requires ANNAS_ARCHIVE_KEY for member downloads.")
    # Always send the credential to the configured API origin, never the input URL.
    base = os.environ.get("ANNAS_ARCHIVE_BASE_URL", "https://annas-archive.gl")
    origin = urllib.parse.urlsplit(base)
    if origin.scheme != "https" or not origin.hostname or origin.username or origin.password or origin.path.strip("/") or origin.query or origin.fragment:
        sys.exit("ANNAS_ARCHIVE_BASE_URL must be a trusted HTTPS origin.")
    query = urllib.parse.urlencode({"md5": md5, "key": key})
    url = base.rstrip("/") + "/dyn/api/fast_download.json?" + query
    try:
        # Disable redirects on the credentialed request and avoid logging signed URLs.
        client = urllib.request.build_opener(NoRedirect())
        with client.open(urllib.request.Request(url, headers=UA), timeout=30) as response:
            link = json.load(response).get("download_url")
        if not isinstance(link, str) or urllib.parse.urlsplit(link).scheme != "https":
            sys.exit("Anna's Archive returned no HTTPS download URL for this file.")
    except urllib.error.HTTPError as exc:
        sys.exit(f"Anna's Archive API returned HTTP {exc.code}.")
    except (OSError, HTTPException, ValueError, AttributeError):
        sys.exit("Anna's Archive API was unavailable or returned invalid metadata.")
    try:
        path = download_pdf(link, out, expected_md5=md5)
    except urllib.error.HTTPError as exc:
        sys.exit(f"Anna's Archive download returned HTTP {exc.code}.")
    except InvalidPDF as exc:
        sys.exit(f"Anna's Archive PDF verification failed: {exc}.")
    except (OSError, HTTPException, ValueError):
        sys.exit("Anna's Archive PDF download could not be completed.")
    print(f"Anna's Archive PDF: {path}")
    return pdf_to_text(path, out)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def cmd_text(a):
    os.makedirs(a.o, exist_ok=True)
    if a.source == "sci-hub":
        return scihub_text(a.id, a.o)
    if os.path.exists(a.id):
        return pdf_to_text(a.id, a.o)
    md5 = archive_md5(a.id)
    if md5:
        return anna_text(md5, a.o)
    fallback_doi = None
    if a.id.startswith("http") and not re.match(r"https?://(arxiv|doi|dx\.doi|openalex)\.org/", a.id):
        urls = [a.id]
    else:
        kind, v = norm_id(a.id)
        if kind == "arxiv":
            return arxiv_source(v, a.o)
        try:
            w = oa_work(a.id) or {}
        except SystemExit as exc:
            print(f"OpenAlex unavailable: {exc}", file=sys.stderr)
            w = {}
        fallback_doi = v if kind == "doi" else w.get("doi")
        s2p = (s2(f"/paper/DOI:{v}", optional=True, fields="externalIds,openAccessPdf") if kind == "doi" else None) or {}
        locs = w.get("locations", [])
        arx = (s2p.get("externalIds") or {}).get("ArXiv") or next(
            (m.group(1) for l in locs for m in [re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})",
                                                          (l.get("landing_page_url") or "") + " " + (l.get("pdf_url") or ""))] if m), None)
        if arx:
            print(f"arXiv copy: {arx}")
            try:
                return arxiv_source(arx, a.o)
            except (SystemExit, OSError) as exc:
                print(f"arXiv unavailable: {exc}", file=sys.stderr)
        urls = [l["pdf_url"] for l in locs if l.get("pdf_url")]
        urls += [u for u in [(s2p.get("openAccessPdf") or {}).get("url")] if u]
    for url in dict.fromkeys(urls):
        host = urllib.parse.urlsplit(url).hostname
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            continue
        try:
            path = download_pdf(url, a.o)
        except urllib.error.HTTPError as exc:
            print(f"{host} returned HTTP {exc.code}", file=sys.stderr)
            continue
        except (OSError, HTTPException, ValueError):
            print(f"Could not download a complete PDF from {host}", file=sys.stderr)
            continue
        print(f"PDF from {host}: {path}")
        return pdf_to_text(path, a.o)
    if fallback_doi:
        return scihub_text(fallback_doi, a.o)
    sys.exit("no PDF could be fetched. Next: search the title on arXiv and the authors' pages, "
             "then library access, interlibrary loan, or ask the author.")


def arxiv_source(aid, out):
    body = fetch(f"https://arxiv.org/e-print/{aid}", raw=True)
    if not body or body.startswith(b"%PDF-"):
        pdf = body or fetch(f"https://arxiv.org/pdf/{aid}", raw=True)
        if not pdf or not pdf.startswith(b"%PDF-"):
            sys.exit(f"arXiv returned no source or PDF for {aid}")
        path = os.path.join(out, "paper.pdf")
        with open(path, "wb") as handle:
            handle.write(pdf)
        return pdf_to_text(path, out)
    d = os.path.join(out, f"arxiv-{aid}")
    os.makedirs(d, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:*") as t:
            t.extractall(d, filter="data")
    except tarfile.ReadError:
        open(os.path.join(d, "main.tex"), "wb").write(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)
    tex = [os.path.join(r, f) for r, _, fs in os.walk(d) for f in fs if f.endswith(".tex")]
    if not tex:
        print("no LaTeX in the source (PDF-only submission); fetching the PDF")
        open(os.path.join(out, "paper.pdf"), "wb").write(fetch(f"https://arxiv.org/pdf/{aid}", raw=True))
        return pdf_to_text(os.path.join(out, "paper.pdf"), out)
    print(f"LaTeX source (equations exact) in {d}:")
    for f in sorted(tex):
        print("  ", f)


def pdf_to_text(path, out):
    txt = os.path.join(out, os.path.splitext(os.path.basename(path))[0] + ".txt")
    if not shutil.which("pdftotext"):
        sys.exit("install poppler (brew install poppler) for pdftotext")
    subprocess.run(["pdftotext", "-layout", path, txt], check=True)
    print(f"text (equations approximate) in {txt}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    legacy = sys.argv[1:2] in (["s2"], ["zb"], ["crossref"])
    for name in ([sys.argv[1]] if legacy else ["search"]):
        q = sub.add_parser(name)
        q.add_argument("query")
        q.add_argument("-n", type=int, default=20)
        q.set_defaults(since=None, oa=False)
        if name == "search":
            q.add_argument("--since", type=int)
            q.add_argument("--semantic", action="store_true", help=argparse.SUPPRESS)
            q.add_argument("--oa", action="store_true")
    for name, n in (("get", 0), ("cites", 25), ("refs", 0), ("related", 10)):
        q = sub.add_parser(name)
        q.add_argument("id")
        q.add_argument("-n", type=int, default=n)
        if name == "cites":
            q.add_argument("-q", help="keep only citing works that match these words")
    q = sub.add_parser("text")
    q.add_argument("--source", choices=("auto", "sci-hub"), default="auto",
                   help=argparse.SUPPRESS)
    q.add_argument("id", help="DOI, arXiv or OpenAlex ID, PDF file or URL, or Anna’s Archive MD5 or /md5/ link")
    q.add_argument("-o", default="papers-text", metavar="DIR", help="output directory (default: papers-text)")
    a = p.parse_args()
    {"crossref": cmd_search, "search": cmd_search, "s2": cmd_search, "zb": cmd_search, "get": cmd_get, "related": cmd_related, "text": cmd_text,
     "cites": lambda a: cmd_graph(a, "cites"), "refs": lambda a: cmd_graph(a, "refs")}[a.cmd](a)


if __name__ == "__main__":
    main()
