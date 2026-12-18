import types
import urllib.parse
from unittest import mock

import pytest

from test.helper import FakeYDL
from yt_dlp.extractor import YoutubeIE

VIDEO_ID = 'abcdefghijk'
FRAGMENT_DURATION = 2
START_HEAD = 100


class FakeClock:
    def __init__(self):
        self.now = 1_000_000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock():
    clock = FakeClock()
    with mock.patch('time.time', clock.time), mock.patch('time.sleep', clock.sleep):
        yield clock


def make_ie(clock, head=None, **youtube_args):
    """A YoutubeIE whose live stream head moves forward one fragment every FRAGMENT_DURATION seconds"""
    ie = YoutubeIE(FakeYDL({'extractor_args': {'youtube': youtube_args}}))
    started = clock.now

    def request_webpage(request, *args, **kwargs):
        latest = head if head is not None else START_HEAD + int((clock.now - started) // FRAGMENT_DURATION)
        return types.SimpleNamespace(headers={'X-Head-Seqnum': str(latest)}, close=lambda: None)

    ie._request_webpage = request_webpage
    ie.to_screen = mock.MagicMock()
    ie.report_warning = mock.MagicMock()
    return ie


def fragments(ie, ctx, live_end, fragment_duration=FRAGMENT_DURATION):
    def url_feed(itag, client_name, delay):
        return 'https://rr1---sn-test.googlevideo.com/videoplayback?itag=140', True

    gen = ie._live_adaptive_fragments(
        VIDEO_ID, 140, 'web', None, url_feed, None, fragment_duration, {}, ctx, live_end=live_end)
    return [int(urllib.parse.parse_qs(urllib.parse.urlparse(f['url']).query)['sq'][0]) for f in gen]


def messages(mock_method):
    return [call.args[0] for call in mock_method.call_args_list]


class TestLiveAdaptiveFragmentsEnd:
    @pytest.mark.parametrize('extra_secs, end', [
        (6, START_HEAD + 3),
        # Rounded up to whole fragments
        (5, START_HEAD + 3),
        (0.5, START_HEAD + 1),
        (0, START_HEAD),
    ])
    def test_stops_at_end_fragment(self, clock, extra_secs, end):
        ie = make_ie(clock)
        ctx = {}
        assert fragments(ie, ctx, {'extra_secs': extra_secs}) == list(range(end + 1))
        assert messages(ie.to_screen) == [
            (f'{VIDEO_ID}: Downloading until fragment {end}: {extra_secs:g} seconds after fragment {START_HEAD}, '
             f'the latest when the download started')]
        # Saved in the .ytdl file for resuming
        assert ctx['extra_state'] == {'youtube_live_start_head_seq': START_HEAD}

    def test_formats_end_at_the_same_fragment(self, clock):
        ie = make_ie(clock)
        live_end = {'extra_secs': 6}
        assert fragments(ie, {}, live_end) == list(range(START_HEAD + 3 + 1))
        # The second format starts later, when the latest fragment is a later one
        clock.sleep(20)
        ctx = {}
        assert fragments(ie, ctx, live_end) == list(range(START_HEAD + 3 + 1))
        assert ctx['extra_state'] == {'youtube_live_start_head_seq': START_HEAD}
        assert len(messages(ie.to_screen)) == 1

    def test_resume_keeps_end(self, clock):
        ie = make_ie(clock)
        ctx = {'extra_state': {'youtube_live_start_head_seq': 90}}
        assert fragments(ie, ctx, {'extra_secs': 6}) == list(range(90 + 3 + 1))
        assert messages(ie.to_screen) == [
            (f'{VIDEO_ID}: Downloading until fragment 93: 6 seconds after fragment 90, '
             f'the latest when the download first started')]

    def test_unknown_fragment_duration(self, clock):
        # The stream stops moving, so the fragment list ends
        ie = make_ie(clock, head=50)
        assert fragments(ie, {}, {'extra_secs': 6}, fragment_duration=None) == list(range(50 + 1))
        assert messages(ie.report_warning) == [
            'Ignoring live_from_start_extra_secs: the fragment length of this stream is unknown']

    def test_no_limit(self, clock):
        ie = make_ie(clock, head=50)
        assert fragments(ie, {}, None) == list(range(50 + 1))
        assert not messages(ie.to_screen)


class TestLiveFromStartExtraSecsArg:
    @staticmethod
    def prepare(clock, is_live=True, **youtube_args):
        ie = make_ie(clock, **youtube_args)
        fmt = {
            'format_id': '140', 'is_from_start': True, 'protocol': 'https', 'url': 'https://example.com/140',
            '_itag': 140, '_client': 'web', 'target_duration': FRAGMENT_DURATION,
        }
        ie._prepare_live_from_start_formats(
            [fmt], VIDEO_ID, None, f'https://www.youtube.com/watch?v={VIDEO_ID}',
            f'https://www.youtube.com/watch?v={VIDEO_ID}', {}, is_live)
        return ie, fmt

    def test_passed_to_fragments(self, clock):
        _, fmt = self.prepare(clock, live_from_start_extra_secs=['6.5'])
        assert fmt['fragments'].keywords['live_end'] == {'extra_secs': 6.5}

    def test_not_set(self, clock):
        _, fmt = self.prepare(clock)
        assert fmt['fragments'].keywords['live_end'] is None

    @pytest.mark.parametrize('value', ['-1', 'abc', 'inf', 'nan'])
    def test_invalid(self, clock, value):
        ie, fmt = self.prepare(clock, live_from_start_extra_secs=[value])
        assert fmt['fragments'].keywords['live_end'] is None
        assert messages(ie.report_warning) == [
            f'Ignoring live_from_start_extra_secs={value}: expected a number of seconds of 0 or more']

    def test_not_live(self, clock):
        # Post-live: everything is already available, so there is nothing to stop
        ie, _ = self.prepare(clock, is_live=False, live_from_start_extra_secs=['abc'])
        assert not messages(ie.report_warning)
