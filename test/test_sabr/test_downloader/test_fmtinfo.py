from __future__ import annotations

import json
import os
import types
from unittest import mock

import pytest

from yt_dlp import YoutubeDL
from yt_dlp.downloader.sabr import SabrFD
from yt_dlp.downloader.sabr._fd import SabrFdSession
from yt_dlp.downloader.sabr._file import Segment, Sequence
from test.test_sabr.test_stream.helpers import (
    DEFAULT_AUDIO_FORMAT,
    DEFAULT_VIDEO_FORMAT,
    VALID_LIVE_URL,
    VIDEO_PLAYBACK_USTREAMER_CONFIG,
    SabrRequestHandler,
    mock_time,
)
from test.test_sabr.test_stream.test_deep_rewind import SEGMENT_TARGET_DURATION_MS, DeepRewindLiveAVProfile

TOTAL_SEGMENTS = 20
DEEP_REWIND_ARGS = {'youtube': {'enable_live_deep_rewind': ['true']}}


class FromSegmentZeroProfile(DeepRewindLiveAVProfile):
    # Numbers segments from 0 like YouTube does (the base profile starts from 1)
    def segment_start_ms(self, current_segment):
        return (current_segment - self.start_segment_number) * self.segment_target_duration_ms


def _format(format_id, format_type, filepath, live_status='is_live', is_from_start=True):
    return {
        'format_id': str(format_id.itag),
        'protocol': 'sabr',
        'url': VALID_LIVE_URL,
        'ext': 'mp4',
        'filepath': filepath,
        'acodec': 'none' if format_type == 'video' else 'mp4a.40.2',
        'vcodec': 'none' if format_type == 'audio' else 'avc1.4d401f',
        'is_from_start': is_from_start,
        '_sabr_config': {
            'client_name': 'web',
            'client_info': {'client_name': 'WEB', 'client_version': '1.0'},
            'video_playback_ustreamer_config': VIDEO_PLAYBACK_USTREAMER_CONFIG,
            'live_status': live_status,
            'video_id': 'test_video_id',
            'itag': format_id.itag,
            'last_modified': format_id.lmt,
            'target_duration_sec': SEGMENT_TARGET_DURATION_MS // 1000,
            'reload_config_fn': lambda *_: None,
        },
    }


def _info_dict(filename, output_filename=None, **format_kwargs):
    base = os.path.splitext(filename)[0]
    return {
        'requested_formats': [
            _format(DEFAULT_VIDEO_FORMAT, 'video', f'{base}.f{DEFAULT_VIDEO_FORMAT.itag}.mp4', **format_kwargs),
            _format(DEFAULT_AUDIO_FORMAT, 'audio', f'{base}.f{DEFAULT_AUDIO_FORMAT.itag}.mp4', **format_kwargs),
        ],
        '_filename': output_filename or filename,
    }


def _finished_ranges(session):
    # The (first, last) segment numbers of each run of consecutive finished segments, per format
    return {
        name: sorted(
            (sequence.first_segment.sequence_number, sequence.last_segment.sequence_number)
            for sequence in writer.state.sequences if sequence.last_segment)
        for name, writer in session.writers.items()
    }


def _segment_count(ranges):
    return sum(last - first + 1 for first, last in ranges)


def _download(logger, filename, profile, info_dict=None, extractor_args=DEEP_REWIND_ARGS):
    """Run the SABR downloader against the mock server. Returns what each format writer
    had finished when the format info file was written, once per write."""
    original_write = SabrFdSession._write_fmtinfo
    writes = []

    def record_write(session, deep_rewind_from_frag_1):
        writes.append(_finished_ranges(session))
        return original_write(session, deep_rewind_from_frag_1)

    params = {'logger': logger, 'noprogress': True}
    if extractor_args:
        params['extractor_args'] = extractor_args
    with YoutubeDL(params) as ydl:
        rh = SabrRequestHandler(sabr_response_processor=profile)
        with (
            mock.patch.object(ydl, 'urlopen', rh.send),
            mock.patch.object(SabrFdSession, '_write_fmtinfo', autospec=True, side_effect=record_write),
        ):
            SabrFD(ydl, ydl.params).real_download(filename, info_dict or _info_dict(filename))
    return writes


def _read_fmtinfo(filename):
    with open(filename + '.fmtinfo.json', encoding='utf-8') as f:
        return json.load(f)


def _profile(cls=DeepRewindLiveAVProfile, **options):
    return cls({
        'total_segments': TOTAL_SEGMENTS,
        'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
        'dvr_segments': 6,
        **options,
    })


class TestFmtinfoDownload:
    @mock_time
    def test_deep_rewind(self, logger, filename):
        # DVR disabled: deep rewind downloads the stream from segment 1
        writes = _download(logger, filename, _profile())

        assert _read_fmtinfo(filename) == {
            'video': DEFAULT_VIDEO_FORMAT.itag,
            'audio': DEFAULT_AUDIO_FORMAT.itag,
            'deep_rewind_from_frag_1': True,
        }
        # Written once, as soon as deep rewind got segment 1 of both formats, not at the end of the download
        assert len(writes) == 1
        for ranges in writes[0].values():
            assert ranges[0][0] == 1
            assert _segment_count(ranges) < TOTAL_SEGMENTS

    @mock_time
    def test_layout(self, logger, filename):
        _download(logger, filename, _profile())
        with open(filename + '.fmtinfo.json', encoding='utf-8') as f:
            assert f.read() == (
                '{\n'
                f'    "video": {DEFAULT_VIDEO_FORMAT.itag},\n'
                f'    "audio": {DEFAULT_AUDIO_FORMAT.itag},\n'
                '    "deep_rewind_from_frag_1": true\n'
                '}\n')

    @mock_time
    def test_from_segment_zero(self, logger, filename):
        # The whole stream is available: the download starts from segment 0 without deep rewind
        writes = _download(logger, filename, _profile(
            FromSegmentZeroProfile, start_segment_number=0, advertised_min_segment=0))

        assert _read_fmtinfo(filename)['deep_rewind_from_frag_1'] is False
        # Written as soon as a format got segment 0
        assert len(writes) == 1
        assert any(writes[0].values())
        for ranges in writes[0].values():
            assert not ranges or ranges[0][0] == 0
            assert _segment_count(ranges) < TOTAL_SEGMENTS

    @mock_time
    def test_server_refuses_rewind(self, logger, filename):
        # Deep rewind gives up, so the download starts from the live edge
        writes = _download(logger, filename, _profile(ignore_rewind=True))

        assert _read_fmtinfo(filename)['deep_rewind_from_frag_1'] is False
        # Written when deep rewind gave up, not at the end of the download
        assert len(writes) == 1
        for ranges in writes[0].values():
            assert ranges[0][0] == 7
            assert _segment_count(ranges) < TOTAL_SEGMENTS - 6

    @mock_time
    def test_overwrites_existing_file(self, logger, filename):
        with open(filename + '.fmtinfo.json', 'w', encoding='utf-8') as f:
            f.write('old content that is not json')
        _download(logger, filename, _profile())

        assert _read_fmtinfo(filename)['deep_rewind_from_frag_1'] is True
        assert [f for f in os.listdir(os.path.dirname(filename)) if f.endswith('.tmp')] == []

    @mock_time
    def test_written_next_to_final_output(self, logger, filename):
        # With --paths temp:, the formats are downloaded in the temporary folder
        # but the format info file goes next to the final output file
        home, name = os.path.split(filename)
        temp_filename = os.path.join(home, 'temp', name)
        os.makedirs(os.path.dirname(temp_filename))
        _download(logger, temp_filename, _profile(), info_dict=_info_dict(temp_filename, output_filename=filename))

        assert _read_fmtinfo(filename)['deep_rewind_from_frag_1'] is True
        assert not os.path.exists(temp_filename + '.fmtinfo.json')

    @mock_time
    def test_not_written_without_deep_rewind(self, logger, filename):
        writes = _download(logger, filename, _profile(), extractor_args=None)

        assert writes == []
        assert not os.path.exists(filename + '.fmtinfo.json')

    @mock_time
    def test_not_written_without_live_from_start(self, logger, filename):
        writes = _download(logger, filename, _profile(), info_dict=_info_dict(filename, is_from_start=False))

        assert writes == []
        assert not os.path.exists(filename + '.fmtinfo.json')


def _sequence(first, last):
    def segment(number):
        return Segment(segment_id=str(number), sequence_number=number)
    return Sequence(sequence_id=str(first), first_segments=[segment(first)], last_segments=[segment(last)])


def _session(video_sequences=(), audio_sequences=(), gave_up=False, audio=True):
    # A session with format writers that have finished the given sequences
    session = SabrFdSession.__new__(SabrFdSession)
    session.video_format = {'display_name': '248', 'format_id': DEFAULT_VIDEO_FORMAT}
    session.audio_format = {'display_name': '140', 'format_id': DEFAULT_AUDIO_FORMAT} if audio else None
    session.writers = {
        '248': types.SimpleNamespace(state=types.SimpleNamespace(sequences=list(video_sequences)))}
    if audio:
        session.writers['140'] = types.SimpleNamespace(state=types.SimpleNamespace(sequences=list(audio_sequences)))
    session.stream = types.SimpleNamespace(deep_rewind_gave_up=gave_up)
    return session


class TestFmtinfoDeepRewindFromFrag1:
    @pytest.mark.parametrize('video_sequences, audio_sequences, expected', [
        ([_sequence(1, 3)], [_sequence(1, 3)], True),
        ([_sequence(0, 3)], [_sequence(0, 3)], False),
        # the earliest sequence counts, not the first one created
        ([_sequence(20617, 20618), _sequence(1, 3)], [_sequence(20617, 20618), _sequence(1, 3)], True),
        ([_sequence(20617, 20618)], [_sequence(20617, 20618)], None),
        # a format that starts from segment 0 cannot start from segment 1 later
        ([_sequence(1, 3)], [_sequence(0, 3)], False),
        ([_sequence(0, 3)], [], False),
        # the audio may still be rewound to segment 1
        ([_sequence(20617, 20618), _sequence(1, 3)], [_sequence(20617, 20618)], None),
        ([_sequence(1, 3)], [], None),
        ([], [], None),
    ], ids=[
        'both from 1', 'both from 0', 'rewound after live edge', 'live edge only',
        'audio from 0', 'video from 0, audio missing', 'audio not rewound yet', 'audio missing', 'nothing yet'])
    def test_while_downloading(self, video_sequences, audio_sequences, expected):
        assert _session(video_sequences, audio_sequences)._fmtinfo_deep_rewind_from_frag_1() is expected

    @pytest.mark.parametrize('video_sequences, audio_sequences, expected', [
        ([_sequence(20617, 20618)], [_sequence(20617, 20618)], False),
        ([_sequence(20617, 20618), _sequence(1, 3)], [_sequence(20617, 20618)], False),
        ([_sequence(1, 3)], [], False),
        ([_sequence(1, 3)], [_sequence(1, 3)], True),
    ], ids=['live edge only', 'only video rewound', 'audio missing', 'both from 1'])
    def test_gave_up(self, video_sequences, audio_sequences, expected):
        session = _session(video_sequences, audio_sequences, gave_up=True)
        assert session._fmtinfo_deep_rewind_from_frag_1() is expected

    @pytest.mark.parametrize('video_sequences, audio_sequences, expected', [
        ([_sequence(20617, 20700)], [_sequence(20617, 20700)], False),
        ([_sequence(20617, 20700), _sequence(1, 50)], [_sequence(20617, 20700)], False),
        ([_sequence(1, 50)], [], False),
        ([], [], False),
        ([_sequence(1, 50)], [_sequence(1, 50)], True),
    ], ids=['live edge only', 'only video rewound', 'audio missing', 'nothing downloaded', 'both from 1'])
    def test_finished(self, video_sequences, audio_sequences, expected):
        assert _session(video_sequences, audio_sequences)._fmtinfo_deep_rewind_from_frag_1(finished=True) is expected

    def test_video_only(self):
        # Only the formats being downloaded count
        session = _session([_sequence(1, 3)], audio=False)
        assert session._fmtinfo_deep_rewind_from_frag_1() is True


class TestFmtinfoFile:
    def test_audio_only(self, filename):
        session = _session(video_sequences=[], audio_sequences=[_sequence(1, 3)])
        session.video_format = None
        session.fmtinfo_filename = filename + '.fmtinfo.json'
        session.fd = mock.MagicMock()
        session._write_fmtinfo(True)
        assert _read_fmtinfo(filename) == {
            'video': None, 'audio': DEFAULT_AUDIO_FORMAT.itag, 'deep_rewind_from_frag_1': True}

    @pytest.mark.parametrize('filename, info_dict, expected', [
        ('/out/v.mp4', {'_filename': '/out/v.mp4'}, '/out/v.mp4.fmtinfo.json'),
        ('/tmp/v.mp4', {'_filename': '/out/v.mp4'}, '/out/v.mp4.fmtinfo.json'),
        # the downloader's name has the extension used for merging
        ('/tmp/v.mkv', {'_filename': '/out/v.webm'}, '/out/v.mkv.fmtinfo.json'),
        ('/out/v.mp4', {}, '/out/v.mp4.fmtinfo.json'),
        ('-', {'_filename': '-'}, None),
    ], ids=['same folder', 'temp folder', 'corrected extension', 'no output name', 'stdout'])
    def test_filename(self, filename, info_dict, expected):
        expected = expected and os.path.normpath(expected)
        result = SabrFD._fmtinfo_filename(filename, info_dict)
        assert (result and os.path.normpath(result)) == expected
