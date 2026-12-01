---
name: finding-papers
description: Find prior work, follow references and citing papers, and retrieve a paper or inspect its equations from a DOI, title or paper link.
---

1. Write the research question and two searches using different vocabulary. Send public keywords and paper identifiers. Keep private project details local.
2. Run `papers search "title or topic" -n 25`. It searches the indexes together and shows which ones returned each paper. If the results are thin, change the wording and repeat.
3. Choose two to five close papers. Run `papers refs ID` for foundations and `papers cites ID -q "topic"` for follow-ups. Check later corrections and journal versions. Use `papers related DOI` when available. Record the query, rank, DOI and useful citation links.
4. Match title, authors, year and version. For a publisher or ResearchGate link, find its DOI or search the title first. Run `papers get ID`, then `papers text ID -o DIRECTORY`. The text command also takes local PDFs, direct PDF URLs and Anna’s Archive file MD5s or record links. Anna’s Archive member downloads require `ANNAS_ARCHIVE_KEY` in the environment. Use a separate directory per paper. For a DOI, the command also tries Sci-Hub if the other routes fail. Verify the returned document against the citation.
5. Prefer arXiv source for equations. Check symbols, subscripts and assumptions in the typeset paper when extracting from a PDF. For an error bound, record the theorem or equation number, the assumptions, and which error it bounds. Distinguish a proof from a numerical comparison.
6. Report venue, year, DOI, version, source and pages actually read. Interpret citation counts in light of age and field. If retrieval fails, report which paths failed and what you could verify from metadata alone.
