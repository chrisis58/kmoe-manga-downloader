"""在公开结果边界验证书页；不修改协议模型中的原链接。"""

from dataclasses import asdict, replace

import pytest

from examples.shared_models import sample_details
from kmdr import engine as api


def catalog(book):
    other = sample_details().book
    page = api.CatalogPage((other, book, other), page=2, total_pages=3)
    assert page.count == 3 and page.books[0] is page.books[2] is other
    return page.books[1]


def details(book):
    return api.BookDetails(book, ()).book


def plan(book):
    return api.DownloadPlanView(book, (), ".", "epub", "refer", False, (), (), 0, api.QuotaCheck(0, None)).book


@pytest.mark.parametrize("expose", [catalog, details, plan])
@pytest.mark.parametrize(
    "link",
    [
        "/c/1.htm#volumes",
        "https://mock.invalid/m/c/1.htm?from=search",
        "https://mock.invalid:8443/c/aZ90.htm?from=search#volumes",
        "http://mock.invalid/c/7.htm",
        "/m/c/B23.htm",
        "c/a.htm",
        "./m/c/b3.htm",
        "//mock.invalid/c/12a.htm",
    ],
)
def test_public_book_link_keeps_original(expose, link):
    book = replace(sample_details().book, id="", url=link)
    result = expose(book)
    assert result is book and result.url == link and asdict(result)["url"] == link


@pytest.mark.parametrize("expose", [catalog, details, plan])
@pytest.mark.parametrize(
    "link",
    [
        "/dl/1/2/1/2/0/",
        "https://cdn.invalid/temp/private-demo/book.epub",
        "/temp/private-demo/c/1.htm",
        "/c/1.htm/private-demo",
        "/c/1.htm;token=private-demo",
        "/c/1%2Fprivate-demo.htm",
        "https://u:private-demo@mock.invalid/c/1.htm",
        "https://mock.invalid:private-demo/c/1.htm",
        "https://u:private-demo@mock.invalid：443/c/1.htm",
        "https:///c/1.htm",
        "file:///c/1.htm",
        "/c/1.htm?signature=private-demo",
        "/c/1.htm?from=private-demo",
        "/c/1.htm?from=search&token=private-demo",
        "/c/1.htm?from=search&from=search",
        "/c/1.htm?from=search%26key%3Dprivate-demo",
        "/c/1.htm?from=search#volumes=private-demo",
        "/c/1.htm#private-demo",
        "/c/1.htm?from=sea\nrch",
    ],
)
def test_nonpublic_link_rejects_entire_result(expose, link, caplog):
    book = replace(sample_details().book, url=link)
    with pytest.raises(api.BusinessError) as caught:
        expose(book)
    error = caught.value
    assert (error.code, error.diagnostic) == (53, "BOOK_URL_INVALID")
    assert error.__cause__ is error.__context__ is None
    public = repr((str(error), error, vars(error), asdict(error.info), caplog.text))
    assert "private-demo" not in public and link not in public
