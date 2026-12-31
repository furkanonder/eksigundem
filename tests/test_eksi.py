import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from bs4 import BeautifulSoup as Soup
import httpx

from eksi import client, session, terminal
from eksi import pager as pager_mod
from eksi.color import GREEN, RED
from eksi.eksi import Eksi
from eksi.errors import CloudflareError, EksiError
from eksi.pager import Pager, TopicSelector

FIXTURES_DIR = Path(__file__).parent / "fixtures"
CLEARANCE = ("Browser UA", "abc")


def load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text()


def mock_session_client(response: Mock | None = None, exception: Exception | None = None) -> Mock:
    mock_client = Mock()
    if exception is not None:
        mock_client.get = AsyncMock(side_effect=exception)
    else:
        mock_client.get = AsyncMock(return_value=response)
    return mock_client


def status_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", client.BASE_URL)
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError("error", request=request, response=response)


class TestTerminal(unittest.TestCase):
    @patch("shutil.get_terminal_size", return_value=os.terminal_size((40, 10)))
    def test_is_too_small_when_below_min(self, _mock_size):
        """Should detect when both dimensions are below the minimum."""
        assert terminal.is_too_small() is True

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((59, 30)))
    def test_is_too_small_when_only_width_below(self, _mock_size):
        """Should return True when only width is below the minimum."""
        assert terminal.is_too_small() is True

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((100, 17)))
    def test_is_too_small_when_only_height_below(self, _mock_size):
        """Should return True when only height is below the minimum."""
        assert terminal.is_too_small() is True

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 24)))
    def test_is_too_small_when_at_or_above_min(self, _mock_size):
        """Should return False when both dimensions meet the minimum."""
        assert terminal.is_too_small() is False

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((40, 10)))
    def test_too_small_msg_contains_current_and_required_dimensions(self, _mock_size):
        """Message should contain both current dimensions and required minimums."""
        msg = terminal.too_small_msg()
        assert "Terminal boyutu çok küçük:" in msg
        assert "Gerekli boyut:" in msg
        # Current dimensions appear
        assert "40" in msg
        assert "10" in msg
        # Required minimums appear
        assert str(terminal.MIN_COLS) in msg
        assert str(terminal.MIN_LINES) in msg

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((40, 10)))
    def test_too_small_msg_colors_below_min_red(self, _mock_size):
        """Both dimensions below min should be wrapped in RED ANSI codes."""
        msg = terminal.too_small_msg()
        # 40 (cols) and 10 (rows) are both below min - both red
        assert f"{RED}40" in msg
        assert f"{RED}10" in msg
        # Neither should be green
        assert f"{GREEN}40" not in msg
        assert f"{GREEN}10" not in msg

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((100, 10)))
    def test_too_small_msg_colors_per_dimension(self, _mock_size):
        """Width above min should be GREEN; height below min should be RED."""
        msg = terminal.too_small_msg()
        assert f"{GREEN}100" in msg  # cols >= MIN_COLS
        assert f"{RED}10" in msg  # rows < MIN_LINES


class TestGetchar(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.read_fd, self.write_fd = os.pipe()
        self.addCleanup(os.close, self.read_fd)
        self.addCleanup(os.close, self.write_fd)
        stdin = patch("sys.stdin", Mock(fileno=lambda: self.read_fd))
        stdin.start()
        self.addCleanup(stdin.stop)

    async def test_returns_the_key_pressed(self):
        """A single byte comes back as the key."""
        os.write(self.write_fd, b"g")
        assert await terminal.getchar() == "g"

    async def test_cancel_is_delivered_while_waiting(self):
        """Ctrl+C cancels the wait, so one press quits."""
        task = asyncio.create_task(terminal.getchar())
        await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)

    async def test_eof_raises_eoferror(self):
        """A closed stdin raises EOFError."""
        read_fd, write_fd = os.pipe()
        os.close(write_fd)  # no writer left, so the read end is at EOF
        self.addCleanup(os.close, read_fd)
        with patch("sys.stdin", Mock(fileno=lambda: read_fd)), self.assertRaises(EOFError):
            await terminal.getchar()


class TestClient(unittest.IsolatedAsyncioTestCase):
    async def test_get_soup_success(self):
        """Should fetch URL and return BeautifulSoup object."""
        mock_response = Mock(text="<html><body>Test</body></html>")
        mock_client = mock_session_client(response=mock_response)

        with patch("eksi.session.get_client", return_value=mock_client):
            result = await client.get_soup(client.BASE_URL)

        assert isinstance(result, Soup)
        mock_client.get.assert_awaited_once_with(client.BASE_URL)
        mock_response.raise_for_status.assert_called_once()

    async def test_get_soup_404_error(self):
        """Should raise EksiError with 'page not found' message on 404."""
        mock_response = Mock(raise_for_status=Mock(side_effect=status_error(404)))
        mock_client = mock_session_client(response=mock_response)

        with patch("eksi.session.get_client", return_value=mock_client), self.assertRaises(EksiError) as ctx:
            await client.get_soup(client.BASE_URL)
        assert f"{ctx.exception}" == "Sayfa bulunamadı!"

    async def test_get_soup_403_error(self):
        """Should raise EksiError with 'access denied' message on 403."""
        mock_response = Mock(raise_for_status=Mock(side_effect=status_error(403)))
        mock_client = mock_session_client(response=mock_response)

        with patch("eksi.session.get_client", return_value=mock_client), self.assertRaises(EksiError) as ctx:
            await client.get_soup(client.BASE_URL)
        assert f"{ctx.exception}" == "Erişim engellendi!"

    async def test_get_soup_500_error(self):
        """Should raise EksiError with a 'server error' message on 5xx."""
        mock_response = Mock(raise_for_status=Mock(side_effect=status_error(500)))
        mock_client = mock_session_client(response=mock_response)

        with patch("eksi.session.get_client", return_value=mock_client), self.assertRaises(EksiError) as ctx:
            await client.get_soup(client.BASE_URL)
        assert f"{ctx.exception}" == "Sunucu hatası! Lütfen daha sonra tekrar deneyin."

    async def test_get_soup_generic_http_error(self):
        """Should raise EksiError with HTTP code on unhandled status codes."""
        mock_response = Mock(raise_for_status=Mock(side_effect=status_error(429)))
        mock_client = mock_session_client(response=mock_response)

        with patch("eksi.session.get_client", return_value=mock_client), self.assertRaises(EksiError) as ctx:
            await client.get_soup(client.BASE_URL)
        assert "429" in f"{ctx.exception}"

    async def test_get_soup_url_error(self):
        """Should raise EksiError with 'no internet' message on DNS failure."""
        mock_client = mock_session_client(exception=httpx.ConnectError("Name resolution failed"))

        with patch("eksi.session.get_client", return_value=mock_client), self.assertRaises(EksiError) as ctx:
            await client.get_soup(client.BASE_URL)
        assert "Internet bağlantısı yok!" in f"{ctx.exception}"

    async def test_get_soup_generic_url_error(self):
        """Should raise EksiError with 'connection error' message on other ConnectError."""
        mock_client = mock_session_client(exception=httpx.ConnectError("Connection refused"))

        with patch("eksi.session.get_client", return_value=mock_client), self.assertRaises(EksiError) as ctx:
            await client.get_soup(client.BASE_URL)
        assert "Bağlantı hatası:" in f"{ctx.exception}"

    async def test_get_soup_challenge_refreshes_and_retries(self):
        """A challenge, found by its header or its page body, gets one clearance refresh and one retry of the URL."""
        request = httpx.Request("GET", client.BASE_URL)
        page = httpx.Response(200, text="<html><body>ok</body></html>", request=request)
        challenges = {
            "header": httpx.Response(403, headers={"cf-mitigated": "challenge"}, request=request),
            "body": httpx.Response(403, text="<script>window.cf_chl_opt = {}</script>", request=request),
        }
        for found_by, challenge in challenges.items():
            mock_client = Mock(get=AsyncMock(side_effect=[challenge, page]))
            with (
                self.subTest(found_by=found_by),
                patch("eksi.session.get_client", return_value=mock_client),
                patch("eksi.session.refresh_clearance", new_callable=AsyncMock) as mock_refresh,
                patch("eksi.client.terminal.flush"),
            ):
                result = await client.get_soup(client.BASE_URL)
                assert result.body.text == "ok"
                mock_refresh.assert_awaited_once()
                assert mock_client.get.await_count == 2

    async def test_get_soup_challenge_survives_refresh(self):
        """A challenge on the retried request is reported as such, not as a plain access denial."""
        request = httpx.Request("GET", client.BASE_URL)
        challenge = httpx.Response(403, headers={"cf-mitigated": "challenge"}, request=request)
        mock_client = Mock(get=AsyncMock(return_value=challenge))

        with (
            patch("eksi.session.get_client", return_value=mock_client),
            patch("eksi.session.refresh_clearance", new_callable=AsyncMock),
            patch("eksi.client.terminal.flush"),
            self.assertRaises(CloudflareError) as ctx,
        ):
            await client.get_soup(client.BASE_URL)

        assert f"{ctx.exception}" == CloudflareError.msg
        assert mock_client.get.await_count == 2

    async def test_get_topic_page(self):
        """Should parse HTML fixture into (content, author, date) tuples."""
        html = load_fixture("entry_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup):
            entries_iter, more_data_href, more_data_count, current_page, page_count = await client.get_topic_page(
                "/test-topic--1",
            )
            entries = list(entries_iter)
            assert len(entries) == 2
            assert isinstance(entries[0], tuple)
            assert entries[0] == ("Test entry content", "author1", "01.01.2026 10:00")
            assert more_data_href == ""
            assert more_data_count == 0
            assert current_page == 1
            assert page_count == 5

    async def test_get_topics(self):
        """Should parse topic list HTML into (title, href) tuples."""
        html = load_fixture("topic_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup):
            topics = await client.get_topics(3)
            assert len(topics) == 3
            assert topics[0] == ("Topic 1 5", "/topic1--123?a=popular")

    async def test_get_topics_paginates(self):
        """Should fetch multiple pages when count exceeds a single page."""
        page1 = Soup(load_fixture("topic_list_page1.html"), "html.parser")
        page2 = Soup(load_fixture("topic_list_page2.html"), "html.parser")

        with patch.object(client, "get_soup", side_effect=[page1, page2]) as mock_soup:
            topics = await client.get_topics(5)
            assert len(topics) == 5
            assert topics[0] == ("Topic 1 10", "/topic1--1?a=popular")
            assert topics[4] == ("Topic 5 50", "/topic5--5?a=popular")
            assert mock_soup.await_count == 2

    async def test_get_topics_stops_at_requested_count(self):
        """Should stop paginating once count is reached even if more pages exist."""
        page1 = Soup(load_fixture("topic_list_page1.html"), "html.parser")

        with patch.object(client, "get_soup", return_value=page1) as mock_soup:
            topics = await client.get_topics(2)
            assert len(topics) == 2
            assert mock_soup.await_count == 1

    async def test_get_topics_returns_less_when_site_has_fewer(self):
        """Should return all available topics when site has fewer than requested."""
        html = load_fixture("topic_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup):
            topics = await client.get_topics(100)
            assert len(topics) == 3

    async def test_preserves_query_on_initial_load(self):
        """Default page (0) should use the original URL (preserving ?a=popular)."""
        html = load_fixture("entry_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup) as mock_soup:
            await client.get_topic_page("/topic--123?a=popular")
            fetched_url = mock_soup.await_args[0][0]
            assert "?a=popular" in fetched_url

    async def test_preserves_query_on_explicit_page(self):
        """Explicit page number should preserve ?a=popular and append &p=N."""
        html = load_fixture("entry_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup) as mock_soup:
            await client.get_topic_page("/topic--123?a=popular", page=2)
            fetched_url = mock_soup.await_args[0][0]
            assert "a=popular" in fetched_url
            assert "p=2" in fetched_url

    async def test_pagination_without_query(self):
        """Topic path without a query should use ?p=N."""
        html = load_fixture("entry_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup) as mock_soup:
            await client.get_topic_page("/topic--123", page=2)
            fetched_url = mock_soup.await_args[0][0]
            assert "?p=2" in fetched_url

    async def test_detects_more_data_link(self):
        """When a 'more-data' link precedes the entry list, return the count and href."""
        html = load_fixture("entry_more_data.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup):
            entries_iter, more_data_href, more_data_count, current, total = await client.get_topic_page(
                "/test--1?a=popular",
            )
            entries = list(entries_iter)
            assert more_data_count == 2
            assert "focusto" in more_data_href
            assert current == 1
            assert total == 32
            # Only visible entries returned (more-data not fetched yet)
            assert len(entries) == 1
            assert entries[0][1] == "author3"

    async def test_url_links_replaced_with_href(self):
        """External URL links (a.url) should be replaced with their href text."""
        html = load_fixture("entry_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup):
            entries_iter, *_ = await client.get_topic_page("/test-topic--1")
            entries = list(entries_iter)
            # The second entry has a.url link - should show the URL in text
            assert "https://example.com/test" in entries[1][0]
            # bkz link text should remain as-is (not replaced with href)
            assert "/?q=link" not in entries[1][0]

    def test_parse_entry_empty_content(self):
        """Should skip entries with whitespace-only content."""
        html = """
            <li data-id="1">
                <div class="content"></div>
                <a class="entry-author">author</a>
                <a class="entry-date">date</a>
            </li>
        """
        entry = Soup(html, "html.parser").select_one("li")
        assert list(client._parse_entry(entry)) == []

    async def test_pager_info_from_fixture(self):
        """Pager div should provide current_page and page_count."""
        html = load_fixture("entry_more_data.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup):
            _, _, _, current_page, page_count = await client.get_topic_page("/test--1?a=popular")
            assert current_page == 1
            assert page_count == 32


class TestSession(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name) / "eksi" / "clearance.json"
        patcher = patch.object(session, "CACHE_FILE", self.cache)
        self.addCleanup(patcher.stop)
        patcher.start()
        self.addAsyncCleanup(self.reset_holder)

    async def reset_holder(self):
        """The holder is module state: a client left behind by a failed test must not leak into the next one."""
        if (client := session._holder.client) is not None:
            await client.aclose()
        session._holder.client = None

    @patch("eksi.session.get_clearance_from_browser", AsyncMock(return_value=CLEARANCE))
    async def test_refresh_clearance_applies_and_caches(self):
        """The browser's cookie and User-Agent reach the client and the cache, and the next session reuses them."""
        session.open_session()
        await session.refresh_clearance()
        await session.close_session()

        session.open_session()
        reopened = session.get_client()

        assert reopened.cookies["cf_clearance"] == "abc"
        assert reopened.headers["User-Agent"] == "Browser UA"
        assert self.cache.stat().st_mode & 0o777 == 0o600


@patch("sys.stdout")
class TestPager(unittest.IsolatedAsyncioTestCase):
    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50)))
    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, return_value="g")
    async def test_short_content(self, mock_getchar, _mock_size, _mock_stdout):
        """Short content still enters the pager, any key exits."""
        pager = Pager(entries=[(f"line {i}", "author", "date") for i in range(10)])
        await pager.run()
        mock_getchar.assert_awaited_once()

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((40, 10)))
    @patch("eksi.pager.terminal.flush")
    def test_renders_warning_when_too_small(self, mock_flush, _mock_size, _mock_stdout):
        """Pager._render should emit the too-small warning instead of normal content."""
        pager = Pager(entries=[("text", "author", "date")])
        pager._render()
        flushed = "".join(call.args[0] for call in mock_flush.call_args_list)
        assert "Terminal boyutu çok küçük:" in flushed

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 6)))
    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, side_effect=[" ", " ", "g"])
    async def test_with_pause(self, mock_getchar, _mock_size, _mock_stdout):
        """Content exceeds terminal - Space scrolls, non-scroll key exits."""
        pager = Pager(entries=[(f"line {i}", "author", "date") for i in range(12)])
        result = await pager.run()
        assert mock_getchar.await_count == 3
        assert result == "g"

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 6)))
    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, side_effect=[" ", "s"])
    async def test_returns_exit_key(self, mock_getchar, _mock_size, _mock_stdout):
        """Pager returns the key that caused exit."""
        pager = Pager(entries=[(f"line {i}", "author", "date") for i in range(12)])
        result = await pager.run()
        assert mock_getchar.await_count == 2
        assert result == "s"

    async def test_load_entries(self, _mock_stdout):
        """Should fetch entries and return formatted lines."""
        html = load_fixture("entry_list.html")
        real_soup = Soup(html, "html.parser")

        with patch.object(client, "get_soup", return_value=real_soup):
            lines, current_page, page_count, _ = await pager_mod._load_entries("Test Topic", "test-topic")
            assert isinstance(lines, list)
            assert len(lines) > 0
            assert current_page == 1
            assert page_count == 5

    @patch("eksi.pager.client.get_topic_page", return_value=([], "", 0, 1, 1))
    async def test_load_entries_delegates_to_client(self, mock_page, _mock_stdout):
        """Should pass topic URL and page number to client.get_topic_page."""
        await pager_mod._load_entries("Test", "/topic--123?a=popular", page_num=2)
        mock_page.assert_awaited_once_with("/topic--123?a=popular", 2)

    async def test_get_page_first_page_warning(self, _mock_stdout):
        """Page num 0 clamps to 1 and sets a warning."""
        with (
            patch.object(
                pager_mod,
                "_load_entries",
                return_value=([("line", "author", "date")], 1, 10, "/url"),
            ) as mock_load,
            patch.object(Pager, "run", AsyncMock(return_value="g")),
        ):
            cmd, page_num, page_count = await Pager._get_page("title", "/url", 0, 10)
            mock_load.assert_awaited_once_with("title", "/url", 1)
            assert page_num == 1
            assert page_count == 10
            assert cmd == "g"

    async def test_get_page_last_page_warning(self, _mock_stdout):
        """Past last page clamps to page_count and sets warning."""
        with (
            patch.object(
                pager_mod,
                "_load_entries",
                return_value=([("line", "author", "date")], 4, 4, "/url"),
            ) as mock_load,
            patch.object(Pager, "run", AsyncMock(return_value="g")),
        ):
            cmd, page_num, page_count = await Pager._get_page("title", "/url", 5, 4)
            mock_load.assert_awaited_once_with("title", "/url", 4)
            assert page_num == 4
            assert page_count == 4
            assert cmd == "g"

    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, return_value="e")
    @patch("eksi.pager.client.get_topic_page")
    async def test_load_entries_more_data_yes(self, mock_page, _mock_getchar, _mock_stdout):
        """When more-data entries exist and the user presses 'e', reload from focusto URL."""
        mock_page.side_effect = [
            ([("visible", "author1", "date1")], "/t--1?focusto=100", 5, 1, 10),
            ([("more", "author2", "date2")], "", 0, 3, 30),
        ]
        _lines, current_page, page_count, url = await pager_mod._load_entries("T", "/t--1?a=popular")
        assert mock_page.await_count == 2
        mock_page.assert_any_await("/t--1?a=popular", 0)
        mock_page.assert_any_await("/t--1?focusto=100")
        assert current_page == 3
        assert page_count == 30
        # After accepting more-data, url should be stripped of ?a=popular
        assert url == "/t--1"

    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, return_value="h")
    @patch(
        "eksi.pager.client.get_topic_page",
        return_value=([("visible", "author1", "date1")], "/t?focusto=1", 5, 1, 10),
    )
    async def test_load_entries_more_data_no(self, mock_page, _mock_getchar, _mock_stdout):
        """When more-data entries exist and the user presses 'h', keep visible entries."""
        _lines, current_page, page_count, url = await pager_mod._load_entries("T", "/t?a=popular")
        assert mock_page.await_count == 1
        assert current_page == 1
        assert page_count == 10
        # User declined, url kept as-is so popular-view pagination continues
        assert url == "/t?a=popular"

    async def test_enter_topic_first_page(self, _mock_stdout):
        """Pressing 'i' should navigate to page 1."""
        with (
            patch.object(
                pager_mod,
                "_load_entries",
                return_value=([("line", "author", "date")], 5, 10, "/url"),
            ) as mock_load,
            patch.object(Pager, "run", AsyncMock(side_effect=["i", "g"])),
        ):
            await Pager.enter_topic("title", "/url")
            assert mock_load.await_count == 2
            mock_load.assert_any_await("title", "/url", 1)

    async def test_enter_topic_last_page(self, _mock_stdout):
        """Pressing 'e' should navigate to the last page."""
        with (
            patch.object(
                pager_mod,
                "_load_entries",
                return_value=([("line", "author", "date")], 5, 10, "/url"),
            ) as mock_load,
            patch.object(Pager, "run", AsyncMock(side_effect=["e", "g"])),
        ):
            await Pager.enter_topic("title", "/url")
            assert mock_load.await_count == 2
            mock_load.assert_any_await("title", "/url", 10)

    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, return_value="h")
    @patch(
        "eksi.pager.client.get_topic_page",
        return_value=([("visible", "author", "date")], "/t?focusto=1", 5, 1, 10),
    )
    async def test_more_data_prompt_only_on_initial_load(self, mock_page, _mock_getchar, _mock_stdout):
        """More-data prompt should only appear on an initial load (page_num=0), not on pagination."""
        # page_num=2 simulates pagination, should NOT prompt even though more_data_count > 0
        _lines, current_page, _page_count, _url = await pager_mod._load_entries("T", "/t?a=popular", page_num=2)
        assert mock_page.await_count == 1
        assert current_page == 1

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 10)))
    async def test_scroll_arrow_up(self, _mock_size, _mock_stdout):
        """Arrow up should scroll up by one line."""
        pager = Pager(entries=[(f"line {i}", "author", "date") for i in range(20)])
        pager.scroll_pos = 5
        with patch("eksi.pager.terminal.getchar", AsyncMock(side_effect=["[", "A"])):
            await pager._compute_scroll("\x1b")
        assert pager.scroll_pos == 4

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 10)))
    async def test_scroll_home_end(self, _mock_size, _mock_stdout):
        """Home should go to start, End to max scroll."""
        pager = Pager(entries=[(f"line {i}", "author", "date") for i in range(30)])
        pager.scroll_pos = 10
        with patch("eksi.pager.terminal.getchar", AsyncMock(side_effect=["[", "H"])):
            await pager._compute_scroll("\x1b")
        assert pager.scroll_pos == 0
        with patch("eksi.pager.terminal.getchar", AsyncMock(side_effect=["[", "F"])):
            await pager._compute_scroll("\x1b")
        assert pager.scroll_pos == pager.max_scroll

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 10)))
    async def test_scroll_pgup_pgdn(self, _mock_size, _mock_stdout):
        """PgUp/PgDn should scroll by page_size."""
        pager = Pager(entries=[(f"line {i}", "author", "date") for i in range(50)])
        with patch("eksi.pager.terminal.getchar", AsyncMock(side_effect=["[", "6", "~"])):
            await pager._compute_scroll("\x1b")
        assert pager.scroll_pos == pager.page_size
        with patch("eksi.pager.terminal.getchar", AsyncMock(side_effect=["[", "5", "~"])):
            await pager._compute_scroll("\x1b")
        assert pager.scroll_pos == 0


@patch("sys.stdout")
class TestTopicSelector(unittest.IsolatedAsyncioTestCase):
    TOPICS = [("Topic 5", "/topic")] * 5

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((40, 10)))
    @patch("eksi.pager.terminal.flush")
    def test_renders_warning_when_too_small(self, mock_flush, _mock_size, _mock_stdout):
        """TopicSelector._render should emit the too-small warning instead of normal content."""
        with patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50))):
            selector = TopicSelector(self.TOPICS)
        selector._render()
        flushed = "".join(call.args[0] for call in mock_flush.call_args_list)
        assert "Terminal boyutu çok küçük:" in flushed

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50)))
    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, side_effect=["1", "\x7f", "2", "\n"])
    async def test_backspace(self, _mock_getchar, _mock_size, _mock_stdout):
        """Backspace should delete the last digit from the buffer."""
        title, url = await TopicSelector(self.TOPICS).run()
        assert title == "Topic 5"
        assert url == "/topic"

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50)))
    def test_single_word_title(self, _mock_size, _mock_stdout):
        """Single-word titles without a count should not crash."""
        selector = TopicSelector([("test", "/t")])
        assert len(selector.lines) == 1
        assert "test" in selector.lines[0]

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50)))
    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, side_effect=["1", "\n"])
    async def test_select(self, _mock_getchar, _mock_size, _mock_stdout):
        """Digit + enter selects a topic."""
        title, url = await TopicSelector(self.TOPICS).run()
        assert title == "Topic 5"
        assert url == "/topic"

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50)))
    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, side_effect=["9", "\n", "1", "\n"])
    async def test_invalid_then_valid(self, _mock_getchar, _mock_size, _mock_stdout):
        """Invalid index clears the buffer, user can then enter a valid one."""
        title, url = await TopicSelector(self.TOPICS).run()
        assert title == "Topic 5"
        assert url == "/topic"

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50)))
    @patch("eksi.pager.terminal.getchar", new_callable=AsyncMock, side_effect=["\x1b", "[", "B", "1", "\n"])
    async def test_scroll_then_select(self, _mock_getchar, _mock_size, _mock_stdout):
        """Arrow down scrolls a topic list, then digit+enter selects a topic."""
        title, url = await TopicSelector(self.TOPICS).run()
        assert title == "Topic 5"
        assert url == "/topic"

    @patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 50)))
    def test_build_lines(self, _mock_size, _mock_stdout):
        """Should format topics into colored lines."""
        selector = TopicSelector([("Topic 1 5", "/topic1"), ("Topic 2 10", "/topic2")])
        assert len(selector.lines) == 2
        assert "Topic 1" in selector.lines[0]
        assert "Topic 2" in selector.lines[1]


@patch("sys.stdout")
class TestEksi(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.eksi = Eksi(topic_count=10)

    @patch("eksi.eksi.client.get_topics")
    async def test_fetch_topics(self, mock_topics, _mock_stdout):
        """Should fetch topics and populate self.topics."""
        topics = [("Topic 1 5", "/topic1--123?a=popular"), ("Topic 2 10", "/topic2")]
        mock_topics.return_value = topics
        await self.eksi._fetch_topics()
        assert self.eksi.topics == topics

    @patch("eksi.eksi.TopicSelector")
    @patch("eksi.eksi.Pager.enter_topic")
    async def test_prompt_select(self, mock_enter, mock_selector_cls, _mock_stdout):
        """Prompt selects a topic and enters the topic view."""
        mock_selector_cls.return_value.run = AsyncMock(return_value=("Topic 5", "/topic"))
        self.eksi.topics = [("Topic 5", "/topic")] * 5
        mock_enter.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.eksi.prompt()
        mock_enter.assert_awaited_once_with("Topic 5", "/topic")

    @patch("eksi.eksi.TopicSelector")
    async def test_prompt_exit(self, mock_selector_cls, _mock_stdout):
        """Prompt exits when the topic list read is cancelled."""
        mock_selector_cls.return_value.run = AsyncMock(side_effect=asyncio.CancelledError)
        self.eksi.topics = [("t 1", "/t")] * 5
        with self.assertRaises(asyncio.CancelledError):
            await self.eksi.prompt()

    @patch("eksi.eksi.TopicSelector")
    @patch("eksi.eksi.Pager.enter_topic")
    @patch.object(Eksi, "_fetch_topics")
    async def test_prompt_returns_to_topic_list(self, _mock_fetch, mock_enter, mock_selector_cls, _mock_stdout):
        """After entering a topic and returning, the user can select another topic."""
        mock_selector_cls.return_value.run = AsyncMock(
            side_effect=[
                ("Topic A 5", "/a"),
                ("Topic B 10", "/b"),
                asyncio.CancelledError,
            ],
        )
        self.eksi.topics = [("Topic A 5", "/a"), ("Topic B 10", "/b")]
        with self.assertRaises(asyncio.CancelledError):
            await self.eksi.prompt()
        assert mock_enter.await_count == 2
        mock_enter.assert_any_await("Topic A 5", "/a")
        mock_enter.assert_any_await("Topic B 10", "/b")

    @patch("eksi.eksi.terminal.flush")
    @patch("eksi.eksi.session.close_session")
    @patch("eksi.eksi.session.open_session")
    @patch.object(Eksi, "_fetch_topics")
    @patch.object(Eksi, "prompt")
    async def test_main_cleans_up_on_interrupt(
        self,
        _mock_prompt,
        _mock_fetch,
        _mock_open,
        mock_close,
        mock_flush,
        _mock_stdout,
    ):
        """Ctrl+C at the prompt still closes the session and leaves the alternate screen."""
        _mock_prompt.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            await self.eksi.main()
        mock_close.assert_awaited_once()
        flushed = "".join(call.args[0] for call in mock_flush.call_args_list)
        assert terminal.ALT_SCREEN_OFF in flushed
