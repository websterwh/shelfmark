"""Inline HTML samples for Welib scraper tests.

Mirrors the column layout Shelfmark's own Anna's Archive parser expects (see
``shelfmark/release_sources/direct_download/annas_archive.py::_extract_aa_search_result``):
cell 0 cover+record link, 1 title, 2 author, 3 publisher, 4 year, 7 language, 8 content,
9 format, 10 size. These are synthetic fixtures for this test suite only.
"""

RECORD_ID = "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1"
RECORD_ID_2 = "b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2"

SEARCH_HTML = f"""
<html><body>
<table>
  <tbody>
    <tr>
      <td><a href="/md5/{RECORD_ID}"><img src="/img/cover1.jpg"></a></td>
      <td><span>Test Book One</span></td>
      <td><span>Jane Author</span></td>
      <td><span>Example Press</span></td>
      <td><span>2021</span></td>
      <td><span>-</span></td>
      <td><span>-</span></td>
      <td><span>English [en]</span></td>
      <td><span>book (fiction)</span></td>
      <td><span>epub</span></td>
      <td><span>1.1 MB</span></td>
    </tr>
    <tr>
      <td><a href="/md5/{RECORD_ID_2}"><img src="/img/cover2.jpg"></a></td>
      <td><span>Test Book Two</span></td>
      <td><span>Jane Author</span></td>
      <td><span>Example Press</span></td>
      <td><span>2022</span></td>
      <td><span>-</span></td>
      <td><span>-</span></td>
      <td><span>English [en]</span></td>
      <td><span>book (nonfiction)</span></td>
      <td><span>pdf</span></td>
      <td><span>4.2 MB</span></td>
    </tr>
    <tr>
      <td>Advertisement</td>
    </tr>
  </tbody>
</table>
</body></html>
"""

EMPTY_SEARCH_HTML = """
<html><body><table><tbody></tbody></table></body></html>
"""

NO_TABLE_HTML = """
<html><body><div id="challenge">Checking your browser...</div></body></html>
"""

BOOK_PAGE_HTML = f"""
<html><body>
<h1>Test Book One</h1>
<a href="/slow_download/{RECORD_ID}/0/0">Download</a>
</body></html>
"""

BOOK_PAGE_HTML_NO_DOWNLOAD = """
<html><body><h1>Test Book One</h1></body></html>
"""

INTERSTITIAL_HTML = """
<html><body>
<p>Your download is ready.</p>
<a href="https://files.example/book.epub" download>Download now</a>
</body></html>
"""

INTERSTITIAL_HTML_NO_LINK = """
<html><body><p>Please wait...</p></body></html>
"""
