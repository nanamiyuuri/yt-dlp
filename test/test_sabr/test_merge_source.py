import types

import pytest

from test.helper import FakeYDL
from test.test_sabr.test_youtube_live_formats import VIDEO_ID, extract_formats, make_player_response
from yt_dlp.downloader.sabr import SabrFD
from yt_dlp.extractor import YoutubeIE


def make_raw_player_response(client, **kwargs):
    """Player response as returned by the API, before _extract_player_responses adds the client details"""
    player_response = make_player_response(client, **kwargs)
    player_response['streamingData'] = {
        key: value for key, value in player_response['streamingData'].items() if not key.startswith('__yt_dlp_')}
    return {
        'videoDetails': {'videoId': VIDEO_ID, 'isLive': True},
        'playabilityStatus': {'status': 'OK'},
        **player_response,
    }


class YDL(FakeYDL):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.downloaded_info_dicts = []

    def process_info(self, info_dict):
        self.downloaded_info_dicts.append(info_dict.copy())


def select(formats, format_spec, params=None, **info):
    ydl = YDL({'format': format_spec, **(params or {})})
    ydl.process_ie_result({
        'id': 'test',
        'title': 'test',
        'extractor': 'test',
        'extractor_key': 'Test',
        'webpage_url': 'https://example.com/',
        'formats': formats,
        **info,
    })
    return ydl.downloaded_info_dicts[0]


def source_of(fmt):
    # Where the format would be downloaded from
    return fmt['url'].rpartition('/')[2]


def selected(info):
    return [(f['format_id'], source_of(f)) for f in info.get('requested_formats', [info])]


def make_format(format_id, source=None, *, video=False, quality=0, acodec='mp4a.40.2', alternatives=()):
    fmt = {
        'format_id': format_id,
        'url': f'https://example.com/{source or "nosource"}',
        'ext': 'mp4' if video else 'm4a',
        'vcodec': 'avc1.64002a' if video else 'none',
        'acodec': 'none' if video else acodec,
        'quality': quality,
    }
    if source:
        fmt['_merge_source'] = source
    if alternatives:
        fmt['_merge_source_alternatives'] = {
            alt: {'url': f'https://example.com/{alt}', '_merge_source': alt} for alt in alternatives}
    return fmt


class TestSameMergeSourceSelection:
    def test_audio_from_source_of_video(self):
        formats = [
            make_format('303', 'web', video=True),
            make_format('140', 'mweb', alternatives=['web']),
        ]
        info = select(formats, 'bv+ba')
        assert selected(info) == [('303', 'web'), ('140', 'web')]
        # The listed format is not changed
        assert source_of(next(f for f in info['formats'] if f['format_id'] == '140')) == 'mweb'

    def test_format_ids(self):
        formats = [
            make_format('303', 'web', video=True),
            make_format('140', 'mweb', alternatives=['web']),
        ]
        assert selected(select(formats, '303+140')) == [('303', 'web'), ('140', 'web')]

    def test_best_audio_of_video_source(self):
        formats = [
            make_format('303', 'web', video=True),
            make_format('251', 'mweb', quality=2, acodec='opus'),
            make_format('140', 'mweb', quality=1, alternatives=['web']),
        ]
        assert selected(select(formats, 'ba')) == [('251', 'mweb')]
        assert selected(select(formats, 'bv+ba')) == [('303', 'web'), ('140', 'web')]

    def test_filters_apply_to_source_formats(self):
        formats = [
            make_format('303', 'web', video=True),
            make_format('140', 'web', quality=2),
            make_format('251', 'mweb', quality=1, acodec='opus', alternatives=['web']),
        ]
        assert selected(select(formats, 'bv+ba')) == [('303', 'web'), ('140', 'web')]
        assert selected(select(formats, 'bv+ba[acodec=opus]')) == [('303', 'web'), ('251', 'web')]
        assert selected(select(formats, 'bv+(ba[acodec=vorbis]/ba[acodec=opus])')) == [('303', 'web'), ('251', 'web')]

    def test_video_source_prioritized(self):
        formats = [
            make_format('299', 'tv', video=True, quality=1),
            make_format('303', 'web', video=True, quality=2),
            make_format('140', 'tv', quality=2, alternatives=['web']),
            make_format('251', 'tv', quality=1, acodec='opus'),
        ]
        assert selected(select(formats, 'bv+ba')) == [('303', 'web'), ('140', 'web')]
        assert selected(select(formats, '299+ba')) == [('299', 'tv'), ('140', 'tv')]
        assert selected(select(formats, '299+ba[acodec=opus]')) == [('299', 'tv'), ('251', 'tv')]

    def test_video_from_other_source_with_matching_audio(self):
        # The video's source has no audio, but another source offers the same video
        formats = [
            make_format('303', 'web', video=True, alternatives=['mweb']),
            make_format('140', 'mweb'),
        ]
        assert selected(select(formats, 'bv+ba')) == [('303', 'mweb'), ('140', 'mweb')]

    def test_no_matching_source(self):
        # As before: the downloader decides whether these can be downloaded
        formats = [
            make_format('303', 'web', video=True),
            make_format('140', 'mweb'),
        ]
        assert selected(select(formats, 'bv+ba')) == [('303', 'web'), ('140', 'mweb')]
        assert selected(select(formats, 'bv+ba/b')) == [('303', 'web'), ('140', 'mweb')]

    def test_formats_without_source_not_merged_with_source(self):
        formats = [
            make_format('303', 'web', video=True),
            make_format('140', 'mweb', quality=1, alternatives=['web']),
            make_format('233', quality=2),
        ]
        assert selected(select(formats, 'bv+ba')) == [('303', 'web'), ('140', 'web')]

    def test_without_source(self):
        formats = [
            make_format('137', video=True),
            make_format('140', 'mweb', quality=1),
            make_format('251', quality=2, acodec='opus'),
        ]
        assert selected(select(formats, 'bv+ba')) == [('137', 'nosource'), ('251', 'nosource')]
        assert selected(select(formats, 'bv+140')) == [('137', 'nosource'), ('140', 'mweb')]

    def test_first_format_decides(self):
        formats = [
            make_format('303', 'web', video=True, alternatives=['mweb']),
            make_format('140', 'mweb'),
        ]
        assert selected(select(formats, 'ba+bv')) == [('140', 'mweb'), ('303', 'mweb')]

    def test_three_formats(self):
        formats = [
            make_format('303', 'web', video=True),
            make_format('140', 'mweb', alternatives=['web']),
            make_format('251', 'mweb', acodec='opus', alternatives=['web']),
        ]
        info = select(formats, 'bv+140+251', {'allow_multiple_audio_streams': True})
        assert selected(info) == [('303', 'web'), ('140', 'web'), ('251', 'web')]


def select_youtube(formats, format_spec, live_status='is_live'):
    ydl = YDL({'format': format_spec, 'live_from_start': True})
    ydl.process_ie_result({
        'id': VIDEO_ID,
        'title': 'test',
        'extractor': 'youtube',
        'extractor_key': 'Youtube',
        'webpage_url': f'https://www.youtube.com/watch?v={VIDEO_ID}',
        'live_status': live_status,
        'is_live': live_status == 'is_live',
        'formats': formats,
    })
    return ydl, ydl.downloaded_info_dicts[0]


def clients_of(info):
    return [(f['format_id'], f['_sabr_config']['client_name']) for f in info['requested_formats']]


class TestYoutubeSabrMergeSource:
    @staticmethod
    def player_responses(po_token='pot'):
        # The first client has no SABR formats, the second (e.g. mweb, added for live m3u8 formats)
        # only the audio format, and the third both
        return [
            make_player_response('tv', sabr=False, https=False),
            make_player_response('mweb', https=False, itags=('140',)),
            make_player_response('web', https=False, po_token=po_token),
        ]

    @pytest.mark.parametrize('live_status', ['is_live', 'post_live'])
    def test_copies_of_other_clients_kept(self, live_status):
        formats = extract_formats(self.player_responses(), live_status=live_status)
        assert {f['format_id']: f['_merge_source'] for f in formats} == {'140': 'mweb', '299': 'web'}
        fmt_140 = next(f for f in formats if f['format_id'] == '140')
        alternative = fmt_140['_merge_source_alternatives']['web']
        assert list(fmt_140['_merge_source_alternatives']) == ['web']
        assert alternative['_merge_source'] == 'web'
        assert alternative['url'] == 'https://rr1---sn-test.googlevideo.com/videoplayback?sabr=1&c=web'
        assert alternative['_sabr_config']['client_name'] == 'web'
        assert alternative['_sabr_config']['itag'] == '140'
        assert '_merge_source_alternatives' not in next(f for f in formats if f['format_id'] == '299')

    @pytest.mark.parametrize('format_spec', ['bv+ba', '299+140', 'bv*+ba/b'])
    def test_selected_formats_download_together(self, format_spec):
        # Regression: 303 (web client) + 140 (mweb client) could not be downloaded from a live stream
        formats = extract_formats(self.player_responses())
        ydl, info = select_youtube(formats, format_spec)
        assert clients_of(info) == [('299', 'web'), ('140', 'web')]

        fd = SabrFD(ydl, {})
        sessions = fd._plan_sessions(fd._group_formats_by_client('test.mp4', info))
        assert len(sessions) == 1
        fd._check_live_sessions(sessions)

    def test_copy_missing_po_token_not_kept(self):
        formats = extract_formats(self.player_responses(po_token=None))
        assert [(f['format_id'], f['_merge_source']) for f in formats] == [('140', 'mweb')]
        assert '_merge_source_alternatives' not in formats[0]

        formats = extract_formats(self.player_responses(po_token=None), format_types=['missing_pot'])
        fmt_140 = next(f for f in formats if f['format_id'] == '140')
        assert list(fmt_140['_merge_source_alternatives']) == ['web']

    def test_broken_copy_not_kept(self):
        android = make_player_response('android', https=False)
        for fmt_stream in android['streamingData']['adaptiveFormats']:
            if fmt_stream['itag'] == 140:
                fmt_stream['audioQuality'] = 'AUDIO_QUALITY_ULTRALOW'
        formats = extract_formats([make_player_response('tv', https=False), android], format_types=['incomplete'])
        assert {f['format_id']: f['_merge_source'] for f in formats} == {'140': 'tv', '299': 'tv'}
        assert list(next(f for f in formats if f['format_id'] == '299')['_merge_source_alternatives']) == ['android']
        assert '_merge_source_alternatives' not in next(f for f in formats if f['format_id'] == '140')

    def test_duplicate_formats(self):
        formats = extract_formats(self.player_responses(), format_types=['duplicate'])
        assert sorted((f['format_id'], f['_merge_source']) for f in formats) == [
            ('140', 'mweb'), ('140', 'web'), ('299', 'web')]
        assert not any('_merge_source_alternatives' in f for f in formats)
        _, info = select_youtube(formats, 'bv+ba')
        assert [client for _, client in clients_of(info)] == ['web', 'web']

    def test_not_live(self):
        formats = extract_formats(
            [make_player_response('mweb', https=False, itags=('140',), live=False),
             make_player_response('web', https=False, live=False)],
            live_status='not_live', live_from_start=False)
        assert {f['format_id']: f['_sabr_config']['client_name'] for f in formats} == {'140': 'mweb', '299': 'web'}
        assert not any('_merge_source' in f or '_merge_source_alternatives' in f for f in formats)


class TestExtraLiveClient:
    """For live streams, _extract_player_responses adds a client (mweb or android) to get muxed m3u8 formats"""

    @pytest.mark.parametrize('authenticated, clients, extra_client, client_itags', [
        # Regression: 303 (web client) + 140 (mweb client) could not be downloaded from a live stream
        (True, ['tv_downgraded', 'web'], 'mweb', {'tv_downgraded': (), 'mweb': ('140',)}),
        (False, ['tv_samsung', 'visionos'], 'android', {'tv_samsung': (), 'android': ('140',)}),
    ])
    def test_selected_formats_download_together(self, monkeypatch, authenticated, clients, extra_client, client_itags):
        ie = YoutubeIE(FakeYDL({
            'live_from_start': True,
            'extractor_args': {'youtube': {'player_skip': ['configs', 'js'], 'formats': ['sabr_live']}},
        }))
        monkeypatch.setattr(YoutubeIE, 'is_authenticated', property(lambda self: authenticated))
        ie._jsc_director = types.SimpleNamespace(providers={'test': types.SimpleNamespace(is_available=lambda: True)})
        monkeypatch.setattr(ie, 'fetch_po_token', lambda *args, **kwargs: 'pot')
        requested = []

        def extract_player_response(client, video_id, **kwargs):
            requested.append(client)
            return make_raw_player_response(client, https=False, itags=client_itags.get(client, ('299', '140')))

        monkeypatch.setattr(ie, '_extract_player_response', extract_player_response)
        prs, player_url_map = ie._extract_player_responses(clients, VIDEO_ID, None, 'web', {}, False, None)
        assert extra_client in requested
        *formats, _ = ie._extract_formats_and_subtitles(VIDEO_ID, prs, player_url_map, 'is_live', None)

        ydl, info = select_youtube(formats, 'bv+ba')
        video_client = clients[-1]
        assert clients_of(info) == [('299', video_client), ('140', video_client)]

        fd = SabrFD(ydl, {})
        sessions = fd._plan_sessions(fd._group_formats_by_client('test.mp4', info))
        assert len(sessions) == 1
        fd._check_live_sessions(sessions)
