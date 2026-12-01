# papers-cli

Search nine scholarly indexes with one command and read papers by DOI, arXiv ID, direct PDF link, or local file. Results include source names and available copies. A failed index reports its error while the other indexes continue.

## Install

Use Python 3.12 or later. PDF text extraction also requires Poppler (`brew install poppler` on macOS).

```sh
git clone https://github.com/Reynear/papers-cli.git
cd papers-cli
mkdir -p ~/.local/bin
install -m 755 papers.py ~/.local/bin/papers
export PATH="$HOME/.local/bin:$PATH"
```

## Use

```sh
papers search "piecewise-linear circuit simulation"
papers text 10.1002/jnm.3205 -o ./reading/galetzka
papers refs 10.1016/j.laa.2014.12.017
papers cites 10.1137/09074721X -q "error bound"
```

OpenAlex, Crossref, Semantic Scholar, zbMATH, CORE, Europe PMC, arXiv, OpenAIRE and DBLP receive the search terms. Optional environment variables are `OPENALEX_API_KEY` and `S2_API_KEY`. DOI retrieval tries manuscript sources and indexed PDFs, then Sci-Hub. Use a separate output folder per paper. Check extracted equations against the manuscript or rendered page.

### Archive downloads

- **Anna’s Archive** supports member downloads by file MD5. Set `ANNAS_ARCHIVE_KEY` in your environment and run `papers text '<archive /md5/ link or 32-character MD5>' -o ./reading/paper`. The CLI calls the member API, downloads its returned HTTPS URL, verifies the PDF header and MD5, then extracts the text. The default API origin is `https://annas-archive.gl`. If you change it with `ANNAS_ARCHIVE_BASE_URL`, that origin receives your key. [API contract](https://annas-archive.gl/dyn/api/fast_download.json)
- **LibGen** support is limited to direct PDF URLs. Pass the file URL to `papers text`. Catalog mirrors checked during development returned placeholders, timed out, or failed TLS verification.
- **Sci-Hub** can also be selected with `papers text DOI --source sci-hub`. Availability varies by paper and host.

### Agent routine

Copy `skills/finding-papers/SKILL.md` into a personal `finding-papers` skill directory for Claude Code or Codex. The CLI also works directly from a shell.
