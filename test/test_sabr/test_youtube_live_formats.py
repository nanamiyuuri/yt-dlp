import base64

import pytest

from test.helper import FakeYDL
from yt_dlp.dependencies import protobug
from yt_dlp.extractor import YoutubeIE
from yt_dlp.extractor.youtube._proto.innertube.xtags import KeyValuePair, XTags
from yt_dlp.extractor.youtube._video import (
    STREAMING_DATA_AVAILABLE_AT_TIMESTAMP,
    STREAMING_DATA_CLIENT_NAME,
    STREAMING_DATA_EXTRACT_HEARTBEAT,
    STREAMING_DATA_FETCH_GVS_PO_TOKEN,
    STREAMING_DATA_INNERTUBE_CONTEXT,
    STREAMING_DATA_IS_PREMIUM_SUBSCRIBER,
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


def make_player_response(client, *, https=True, sabr=True, itags=('299', '140'), live=True, po_token='pot'):
    adaptive_formats = []
    for itag in itags:
        fmt_stream = dict(FORMAT_STREAMS[itag])
        if live:
            fmt_stream['targetDurationSec'] = 5
        if https:
            fmt_stream['url'] = f'https://rr1---sn-test.googlevideo.com/videoplayback?itag={itag}&c={client}'
        adaptive_formats.append(fmt_stream)

    streaming_data = {
        'adaptiveFormats': adaptive_formats,
        STREAMING_DATA_CLIENT_NAME: client,
        STREAMING_DATA_FETCH_GVS_PO_TOKEN: lambda required=False: po_token,
        STREAMING_DATA_IS_PREMIUM_SUBSCRIBER: False,
        STREAMING_DATA_PLAYER_TOKEN_PROVIDED: False,
        STREAMING_DATA_INNERTUBE_CONTEXT: {'client': {'clientName': client.upper(), 'clientVersion': '1.0'}},
        STREAMING_DATA_EXTRACT_HEARTBEAT: lambda *args, **kwargs: None,
        STREAMING_DATA_AVAILABLE_AT_TIMESTAMP: None,
    }
    if sabr:
        streaming_data['serverAbrStreamingUrl'] = f'https://rr1---sn-test.googlevideo.com/videoplayback?sabr=1&c={client}'

    return {
        'streamingData': streaming_data,
        'playerConfig': {
            'mediaCommonConfig': {
                'mediaUstreamerRequestConfig': {
                    'videoPlaybackUstreamerConfig': 'dGVzdA==',
                },
            },
        },
    }


def extract_formats(
        player_responses, live_status='is_live', live_from_start=True, format_types=None, sabr_live=True, **kwargs):
    params = {'live_from_start': live_from_start}
    format_types = [*(format_types or []), *(['sabr_live'] if sabr_live else [])]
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
            make_player_response('android', po_token=po_token),
        ])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]
        assert all(f['_sabr_config']['client_name'] == 'tv_samsung' for f in formats)

    def test_format_without_quality_ordinal(self):
        player_response = make_player_response('tv', https=False)
        for fmt_stream in player_response['streamingData']['adaptiveFormats']:
            del fmt_stream['qualityOrdinal']
        formats = extract_formats([player_response])
        assert summarize(formats) == [
            ('140', 'sabr', True),
            ('299', 'sabr', True),
        ]


AUDIO_TRACKS = {
    'en-US': {'displayName': 'English (United States) original', 'id': 'en-US.4', 'audioIsDefault': True},
    'es': {'displayName': 'Spanish', 'id': 'es.3', 'audioIsDefault': False},
}


def make_xtags(lang):
    return base64.urlsafe_b64encode(protobug.dumps(XTags(tags=[KeyValuePair(key='lang', value=lang)]))).decode()


def with_audio_tracks(player_response):
    """Offer the audio format in each audio track, as for a stream with dubbed audio"""
    adaptive_formats = []
    for fmt_stream in player_response['streamingData']['adaptiveFormats']:
        if 'audioQuality' not in fmt_stream:
            adaptive_formats.append(fmt_stream)
            continue
        for lang, audio_track in AUDIO_TRACKS.items():
            adaptive_formats.append({**fmt_stream, 'audioTrack': dict(audio_track), 'xtags': make_xtags(lang)})
    player_response['streamingData']['adaptiveFormats'] = adaptive_formats
    return player_response


def summarize_tracks(formats):
    return sorted(
        (f['format_id'], f.get('language'), f['protocol'] if f.get('protocol') else 'https', bool(f.get('is_from_start')))
        for f in formats)


def track_formats(formats, protocol='sabr'):
    return {f['language']: f for f in formats if f['format_id'] == '140' and f.get('protocol') == protocol}


class TestAudioTracks:
    # Regression: the stream id of a format with an audio track held the whole audioTrack dict, which cannot
    # be kept in a set, so extracting such a stream failed with "cannot use 'tuple' as a set element"

    def test_sabr_replaces_https_per_audio_track(self):
        formats = extract_formats([with_audio_tracks(make_player_response('tv'))])
        assert summarize_tracks(formats) == [
            ('140', 'en-US', 'sabr', True),
            ('140', 'es', 'sabr', True),
            ('299', None, 'sabr', True),
        ]
        # Each SABR format requests its own audio track
        assert {lang: f['_sabr_config']['xtags'] for lang, f in track_formats(formats).items()} == {
            lang: make_xtags(lang) for lang in AUDIO_TRACKS}

    def test_sabr_replaces_https_from_earlier_client(self):
        formats = extract_formats([
            with_audio_tracks(make_player_response('tv_samsung', sabr=False)),
            with_audio_tracks(make_player_response('web', https=False)),
        ])
        assert summarize_tracks(formats) == [
            ('140', 'en-US', 'sabr', True),
            ('140', 'es', 'sabr', True),
            ('299', None, 'sabr', True),
        ]
        assert all(f['_sabr_config']['client_name'] == 'web' for f in formats)

    def test_https_kept_for_audio_track_without_sabr(self):
        # The second client offers only one of the audio tracks over SABR
        web = with_audio_tracks(make_player_response('web', https=False))
        web['streamingData']['adaptiveFormats'] = [
            fmt_stream for fmt_stream in web['streamingData']['adaptiveFormats']
            if fmt_stream.get('audioTrack', {}).get('id') != 'es.3']
        formats = extract_formats([with_audio_tracks(make_player_response('tv_samsung', sabr=False)), web])
        assert summarize_tracks(formats) == [
            ('140', 'en-US', 'sabr', True),
            ('140', 'es', 'https', True),
            ('299', None, 'sabr', True),
        ]

    def test_duplicate_formats(self):
        formats = extract_formats([with_audio_tracks(make_player_response('tv'))], format_types=['duplicate'])
        assert summarize_tracks(formats) == [
            ('140', 'en-US', 'https', True),
            ('140', 'en-US', 'sabr', True),
            ('140', 'es', 'https', True),
            ('140', 'es', 'sabr', True),
            ('299', None, 'https', True),
            ('299', None, 'sabr', True),
        ]

    @pytest.mark.parametrize('live_status', ['is_live', 'post_live'])
    def test_without_live_from_start(self, live_status):
        formats = extract_formats(
            [with_audio_tracks(make_player_response('tv'))], live_status=live_status, live_from_start=False)
        assert summarize_tracks(formats) == [
            ('140', 'en-US', 'sabr', False),
            ('140', 'es', 'sabr', False),
            ('299', None, 'sabr', False),
        ]

    def test_not_live(self):
        formats = extract_formats(
            [with_audio_tracks(make_player_response('web', https=False, live=False))],
            live_status='not_live', live_from_start=False)
        assert summarize_tracks(formats) == [
            ('140', 'en-US', 'sabr', False),
            ('140', 'es', 'sabr', False),
            ('299', None, 'sabr', False),
        ]

    @pytest.mark.parametrize('live_status', ['is_live', 'post_live'])
    def test_copies_of_other_clients_kept_per_audio_track(self, live_status):
        formats = extract_formats([
            with_audio_tracks(make_player_response('mweb', https=False, itags=('140',))),
            with_audio_tracks(make_player_response('web', https=False)),
        ], live_status=live_status)
        assert summarize_tracks(formats) == [
            ('140', 'en-US', 'sabr', live_status == 'is_live'),
            ('140', 'es', 'sabr', live_status == 'is_live'),
            ('299', None, 'sabr', live_status == 'is_live'),
        ]
        for lang, fmt in track_formats(formats).items():
            assert fmt['_merge_source'] == 'mweb'
            assert list(fmt['_merge_source_alternatives']) == ['web']
            # The copy is of the same audio track
            assert fmt['_merge_source_alternatives']['web']['_sabr_config']['xtags'] == make_xtags(lang)


class TestSabrLiveGate:
    # SABR formats of live and post-live streams are only listed with formats=sabr_live

    def test_live_from_start_uses_https(self):
        formats = extract_formats([make_player_response('tv')], sabr_live=False)
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'https', True),
        ]

    def test_live_from_start_https_kept_over_later_sabr_client(self):
        formats = extract_formats([
            make_player_response('tv_samsung', sabr=False),
            make_player_response('web', https=False),
        ], sabr_live=False)
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'https', True),
        ]
        assert all(f['_client'] == 'tv_samsung' for f in formats)

    def test_live_without_live_from_start(self):
        # The live https formats cannot be downloaded from the current time either,
        # so only the m3u8 formats (not part of this test) remain
        formats = extract_formats([make_player_response('tv')], live_from_start=False, sabr_live=False)
        assert formats == []

    def test_post_live(self):
        formats = extract_formats(
            [make_player_response('tv')], live_status='post_live', live_from_start=False, sabr_live=False)
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'https', True),
        ]

    def test_duplicate_formats(self):
        formats = extract_formats([make_player_response('tv')], format_types=['duplicate'], sabr_live=False)
        assert summarize(formats) == [
            ('140', 'https', True),
            ('299', 'https', True),
        ]

    @pytest.mark.parametrize('live_status', ['not_live', 'was_live'])
    def test_not_live_unaffected(self, live_status):
        formats = extract_formats(
            [make_player_response('web', https=False, live=False)],
            live_status=live_status, live_from_start=False, sabr_live=False)
        assert summarize(formats) == [
            ('140', 'sabr', False),
            ('299', 'sabr', False),
        ]

    @pytest.mark.parametrize('live_status', ['is_live', 'post_live'])
    def test_debug_message(self, monkeypatch, live_status):
        messages = []
        monkeypatch.setattr(YoutubeIE, 'write_debug', lambda self, msg, *args, **kwargs: messages.append(msg))
        extract_formats([make_player_response('tv')], live_status=live_status, sabr_live=False)
        stream = 'live' if live_status == 'is_live' else 'post-live'
        assert messages == [(
            f'{VIDEO_ID}: Skipping sabr formats of this {stream} stream; '
            'pass --extractor-args "youtube:formats=sabr_live" to include them')]

        messages.clear()
        extract_formats([make_player_response('tv')], live_status=live_status)
        assert not any('Skipping sabr formats' in msg for msg in messages)
