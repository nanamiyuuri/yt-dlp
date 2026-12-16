import types

import pytest

from test.helper import FakeYDL
from yt_dlp.downloader.sabr import SabrFD
from yt_dlp.extractor import YoutubeIE
from yt_dlp.extractor.youtube._video import (
    STREAMING_DATA_AVAILABLE_AT_TIMESTAMP,
    STREAMING_DATA_CLIENT_NAME,
    STREAMING_DATA_EXTRACT_HEARTBEAT,
    STREAMING_DATA_FETCH_GVS_PO_TOKEN,
    STREAMING_DATA_INNERTUBE_CONTEXT,
    STREAMING_DATA_IS_PREMIUM_SUBSCRIBER,
    STREAMING_DATA_LIVE_HLS_CLIENT,
    STREAMING_DATA_PLAYER_TOKEN_PROVIDED,
)

VIDEO_ID = 'abcdefghijk'

FORMAT_STREAMS = {
    '299': {
        'itag': 299,
        'mimeType': 'video/mp4; codecs="avc1.64002a"',
        'bitrate': 6000000,
        'width': 1920,
        'height': 1080,
        'fps': 60,
        'quality': 'hd1080',
        'qualityLabel': '1080p60',
        'qualityOrdinal': 'QUALITY_ORDINAL_1080P',
    },
    '140': {
        'itag': 140,
        'mimeType': 'audio/mp4; codecs="mp4a.40.2"',
        'bitrate': 130000,
        'quality': 'tiny',
        'audioQuality': 'AUDIO_QUALITY_MEDIUM',
        'audioSampleRate': '48000',
        'audioChannels': 2,
        'qualityOrdinal': 'QUALITY_ORDINAL_UNKNOWN',
    },
}


def make_raw_player_response(client, *, https=True, sabr=True, itags=('299', '140'), live=True):
    """Player response as returned by the API"""
    adaptive_formats = []
    for itag in itags:
        fmt_stream = dict(FORMAT_STREAMS[itag])
        if live:
            fmt_stream['targetDurationSec'] = 5
        if https:
            fmt_stream['url'] = f'https://rr1---sn-test.googlevideo.com/videoplayback?itag={itag}&c={client}'
        adaptive_formats.append(fmt_stream)

    streaming_data = {'adaptiveFormats': adaptive_formats}
    if sabr:
        streaming_data['serverAbrStreamingUrl'] = f'https://rr1---sn-test.googlevideo.com/videoplayback?sabr=1&c={client}'

    return {
        'videoDetails': {'videoId': VIDEO_ID, 'isLive': live},
        'playabilityStatus': {'status': 'OK'},
        'streamingData': streaming_data,
        'playerConfig': {
            'mediaCommonConfig': {
                'mediaUstreamerRequestConfig': {
                    'videoPlaybackUstreamerConfig': 'dGVzdA==',
                },
            },
        },
    }


def make_player_response(client, *, po_token='pot', live_hls_client=False, **kwargs):
    """Player response after _extract_player_responses has added the client details"""
    player_response = make_raw_player_response(client, **kwargs)
    player_response['streamingData'].update({
        STREAMING_DATA_CLIENT_NAME: client,
        STREAMING_DATA_FETCH_GVS_PO_TOKEN: lambda required=False: po_token,
        STREAMING_DATA_IS_PREMIUM_SUBSCRIBER: False,
        STREAMING_DATA_PLAYER_TOKEN_PROVIDED: False,
        STREAMING_DATA_INNERTUBE_CONTEXT: {'client': {'clientName': client.upper(), 'clientVersion': '1.0'}},
        STREAMING_DATA_EXTRACT_HEARTBEAT: lambda *args, **kwargs: None,
        STREAMING_DATA_AVAILABLE_AT_TIMESTAMP: None,
        STREAMING_DATA_LIVE_HLS_CLIENT: live_hls_client,
    })
    return player_response


def extract_formats(player_responses, live_status='is_live', live_from_start=True, format_types=None, **kwargs):
    params = {'live_from_start': live_from_start}
    if format_types:
        params['extractor_args'] = {'youtube': {'formats': format_types}}
    ie = YoutubeIE(FakeYDL(params))
    *formats, _ = ie._extract_formats_and_subtitles(
        VIDEO_ID, player_responses, {}, live_status, None, **kwargs)
    return formats


def summarize(formats):
    return sorted(
        (f['format_id'], f['protocol'] if f.get('protocol') else 'https', bool(f.get('is_from_start')))
        for f in formats)


class TestLiveFromStartSabrFormats:
    def test_sabr_replaces_https_from_same_client(self):
        formats = extract_formats([make_player_response('tv')])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]

    def test_sabr_replaces_https_from_earlier_client(self):
        # The first client only has https formats, the second only SABR (https formats without a URL)
        formats = extract_formats([
            make_player_response('tv_samsung', sabr=False),
            make_player_response('web', https=False),
        ])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]
        assert all(f['_sabr_config']['client_name'] == 'web' for f in formats)

    def test_https_kept_without_sabr(self):
        formats = extract_formats([make_player_response('tv', sabr=False)])
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'https', True),
        ]

    def test_https_kept_for_streams_without_sabr_equivalent(self):
        formats = extract_formats([
            make_player_response('tv_samsung', sabr=False),
            make_player_response('web', https=False, itags=('299',)),
        ])
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'sabr', True),
        ]

    def test_only_one_sabr_format_per_stream(self):
        formats = extract_formats([
            make_player_response('tv'),
            make_player_response('web', https=False),
        ])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]
        assert all(f['_sabr_config']['client_name'] == 'tv' for f in formats)

    def test_https_kept_when_sabr_is_missing_po_token(self):
        # The web client requires a GVS PO Token for SABR and https
        formats = extract_formats([
            make_player_response('tv', sabr=False),
            make_player_response('web', https=False, po_token=None),
        ])
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'https', True),
        ]

    def test_duplicate_formats_lists_both(self):
        formats = extract_formats([make_player_response('tv')], format_types=['duplicate'])
        assert summarize(formats) == [
            ('140', 'https', True),
            ('140', 'sabr', True),
            ('299', 'https', True),
            ('299', 'sabr', True),
        ]

    def test_prefer_sabr_live_disabled(self):
        # Used when refetching the https formats for the DASH live-from-start downloader
        formats = extract_formats([make_player_response('tv')], prefer_sabr_live=False)
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'https', True),
        ]

    def test_live_without_live_from_start(self):
        # Live https formats are not downloadable from the current time, so only SABR remains
        formats = extract_formats([make_player_response('tv')], live_from_start=False)
        assert summarize(formats) == [
            ('140', 'sabr', False),
            ('299', 'sabr', False),
        ]

    def test_post_live(self):
        formats = extract_formats([make_player_response('tv')], live_status='post_live', live_from_start=False)
        assert summarize(formats) == [
            ('140', 'sabr', False),
            ('299', 'sabr', False),
        ]
        assert all(f['_sabr_config']['live_status'] == 'post_live' for f in formats)

    @pytest.mark.parametrize('live_from_start', [True, False])
    def test_not_live_prefers_https(self, live_from_start):
        formats = extract_formats(
            [make_player_response('tv', live=False)], live_status='not_live', live_from_start=live_from_start)
        assert summarize(formats) == [
            ('140', 'https', False),
            ('299', 'https', False),
        ]

    @pytest.mark.parametrize('po_token', [None, 'pot'])
    def test_extra_live_client_does_not_split_formats(self, po_token):
        # For live streams, the android client is added after the first client to get muxed m3u8 formats.
        # Its formats must not replace or duplicate the first client's SABR formats.
        formats = extract_formats([
            make_player_response('tv_samsung'),
            make_player_response('android', po_token=po_token, live_hls_client=True),
        ])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]
        assert all(f['_sabr_config']['client_name'] == 'tv_samsung' for f in formats)

    @pytest.mark.parametrize('live_from_start', [True, False])
    def test_live_hls_client_does_not_take_sabr_streams(self, live_from_start):
        # The live m3u8 client (mweb) is requested before web. It only has the audio format,
        # which used to be taken from it while the video format came from web, so the two
        # could not be downloaded together.
        formats = extract_formats([
            make_player_response('tv_downgraded', sabr=False, https=False),
            make_player_response('mweb', https=False, itags=('140',), live_hls_client=True),
            make_player_response('web', https=False),
        ], live_from_start=live_from_start)
        assert summarize(formats) == [
            ('140', 'sabr', live_from_start),
            ('299', 'sabr', live_from_start),
        ]
        assert all(f['_sabr_config']['client_name'] == 'web' for f in formats)

    def test_live_hls_client_sabr_used_as_fallback(self):
        # If no other client has SABR formats, the live m3u8 client's SABR formats are used
        formats = extract_formats([
            make_player_response('tv_samsung', sabr=False, https=False),
            make_player_response('android', https=False, live_hls_client=True),
        ])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]
        assert all(f['_sabr_config']['client_name'] == 'android' for f in formats)

    def test_format_without_quality_ordinal(self):
        player_response = make_player_response('tv', https=False)
        for fmt_stream in player_response['streamingData']['adaptiveFormats']:
            del fmt_stream['qualityOrdinal']
        formats = extract_formats([player_response])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]


class TestLiveHlsClient:
    """The client added by _extract_player_responses to get muxed m3u8 formats for live streams"""

    @staticmethod
    def extract_player_responses(monkeypatch, clients, *, authenticated, client_itags):
        ie = YoutubeIE(FakeYDL({
            'live_from_start': True,
            'extractor_args': {'youtube': {'player_skip': ['configs', 'js']}},
        }))
        monkeypatch.setattr(YoutubeIE, 'is_authenticated', property(lambda self: authenticated))
        ie._jsc_director = types.SimpleNamespace(providers={'test': types.SimpleNamespace(is_available=lambda: True)})
        monkeypatch.setattr(ie, 'fetch_po_token', lambda *args, **kwargs: 'pot')
        requested = []

        def extract_player_response(client, video_id, **kwargs):
            requested.append(client)
            return make_raw_player_response(client, https=False, itags=client_itags.get(client, ('299', '140')))

        monkeypatch.setattr(ie, '_extract_player_response', extract_player_response)
        prs, player_url_map = ie._extract_player_responses(
            clients, VIDEO_ID, None, 'web', {}, False, None)
        live_hls_clients = [
            pr['streamingData'][STREAMING_DATA_CLIENT_NAME] for pr in prs
            if pr['streamingData'][STREAMING_DATA_LIVE_HLS_CLIENT]]
        return ie, requested, prs, player_url_map, live_hls_clients

    @pytest.mark.parametrize('authenticated, clients, expected_requested, expected_live_hls', [
        (True, ['tv_downgraded', 'web'], ['tv_downgraded', 'mweb', 'web'], ['mweb']),
        (False, ['tv_samsung', 'visionos'], ['tv_samsung', 'android', 'visionos'], ['android']),
        # A client the user requested is not only a live m3u8 client
        (True, ['mweb', 'web'], ['mweb', 'web'], []),
    ])
    def test_marked(self, monkeypatch, authenticated, clients, expected_requested, expected_live_hls):
        _, requested, _, _, live_hls_clients = self.extract_player_responses(
            monkeypatch, clients, authenticated=authenticated, client_itags={})
        assert requested == expected_requested
        assert live_hls_clients == expected_live_hls

    def test_selected_formats_download_together(self, monkeypatch):
        # Regression: 303 (web client) + 140 (mweb client) could not be downloaded from a live stream
        ie, _, prs, player_url_map, _ = self.extract_player_responses(
            monkeypatch, ['tv_downgraded', 'web'], authenticated=True,
            client_itags={'tv_downgraded': (), 'mweb': ('140',)})
        *formats, _ = ie._extract_formats_and_subtitles(VIDEO_ID, prs, player_url_map, 'is_live', None)
        requested_formats = [
            next(f for f in formats if f['format_id'] == format_id) for format_id in ('299', '140')]
        assert [f['_sabr_config']['client_name'] for f in requested_formats] == ['web', 'web']

        fd = SabrFD(ie._downloader, {})
        sessions = fd._plan_sessions(fd._group_formats_by_client('test.mp4', {'requested_formats': requested_formats}))
        assert len(sessions) == 1
        fd._check_live_sessions(sessions)
