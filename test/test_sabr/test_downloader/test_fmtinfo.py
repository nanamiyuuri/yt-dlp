from __future__ import annotations

import collections
import json
import os
import types
from unittest import mock

import pytest

from yt_dlp import YoutubeDL
from yt_dlp.downloader.sabr import SabrFD
from yt_dlp.downloader.sabr import _fd
from yt_dlp.downloader.sabr._fd import SabrFdSession, SabrFmtinfoFile
from yt_dlp.downloader.sabr._file import Segment, Sequence
from yt_dlp.downloader.sabr._writer import SabrFDFormatWriter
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
VIDEO = DEFAULT_VIDEO_FORMAT.itag
AUDIO = DEFAULT_AUDIO_FORMAT.itag


class FromSegmentZeroProfile(DeepRewindLiveAVProfile):
    # Numbers segments from 0 like YouTube does (the base profile starts from 1)
    def segment_start_ms(self, current_segment):
        return (current_segment - self.start_segment_number) * self.segment_target_duration_ms


def _format(format_id, format_type, filepath, live_status='is_live', is_from_start=True, client_name='web'):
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
            'client_name': client_name,
            'client_info': {'client_name': client_name.upper(), 'client_version': '1.0'},
            'video_playback_ustreamer_config': VIDEO_PLAYBACK_USTREAMER_CONFIG,
            'live_status': live_status,
            'video_id': 'test_video_id',
            'itag': format_id.itag,
            'last_modified': format_id.lmt,
            'target_duration_sec': SEGMENT_TARGET_DURATION_MS // 1000,
            'reload_config_fn': lambda *_: None,
        },
    }


def _info_dict(filename, output_filename=None, video_kwargs=None, audio_kwargs=None, **format_kwargs):
    base = os.path.splitext(filename)[0]
    return {
        'requested_formats': [
            _format(DEFAULT_VIDEO_FORMAT, 'video', f'{base}.f{VIDEO}.mp4', **format_kwargs, **(video_kwargs or {})),
            _format(DEFAULT_AUDIO_FORMAT, 'audio', f'{base}.f{AUDIO}.mp4', **format_kwargs, **(audio_kwargs or {})),
        ],
        '_filename': output_filename or filename,
    }


def _download(logger, filename, profile, info_dict=None, extractor_args=DEEP_REWIND_ARGS):
    """Run the SABR downloader against the mock server. Returns, for each write of the format info file,
    its content and the segment numbers each format had finished by then."""
    writes = []
    finished_segments = collections.defaultdict(list)
    original_write = _fd._write_text_atomically
    original_end_segment = SabrFDFormatWriter.end_segment

    def record_write(filename, text):
        writes.append((json.loads(text), {key: list(value) for key, value in finished_segments.items()}))
        return original_write(filename, text)

    def record_end_segment(writer, part):
        original_end_segment(writer, part)
        if not part.is_init_segment:
            finished_segments[int(writer.info_dict['format_id'])].append(part.sequence_number)

    params = {'logger': logger, 'noprogress': True}
    if extractor_args:
        params['extractor_args'] = extractor_args
    with YoutubeDL(params) as ydl:
        rh = SabrRequestHandler(sabr_response_processor=profile)
        with (
            mock.patch.object(ydl, 'urlopen', rh.send),
            mock.patch.object(_fd, '_write_text_atomically', side_effect=record_write),
            mock.patch.object(SabrFDFormatWriter, 'end_segment', autospec=True, side_effect=record_end_segment),
        ):
            SabrFD(ydl, ydl.params).real_download(filename, info_dict or _info_dict(filename))
    return writes


def _read_fmtinfo(filename):
    with open(filename + '.fmtinfo.json', encoding='utf-8') as f:
        return json.load(f)


def _fmtinfo(video, audio, deep_rewind_from_frag_1):
    return {'video': video, 'audio': audio, 'deep_rewind_from_frag_1': deep_rewind_from_frag_1}


def _profile(cls=DeepRewindLiveAVProfile, **options):
    return cls({
        'total_segments': TOTAL_SEGMENTS,
        'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
        'dvr_segments': 6,
        **options,
    })


def _assert_written_before_end(segments, total=TOTAL_SEGMENTS):
    assert len(segments) < total


class TestFmtinfoDownload:
    @mock_time
    def test_deep_rewind(self, logger, filename):
        # DVR disabled: deep rewind downloads the stream from segment 1
        writes = _download(logger, filename, _profile())

        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, True)
        # Each format is added as soon as deep rewind got its segment 1, not at the end of the download
        assert writes[-1][0] == _fmtinfo(VIDEO, AUDIO, True)
        assert len(writes) <= 2
        for content, segments in writes:
            assert content['deep_rewind_from_frag_1'] is True
            for format_type, format_number in (('video', VIDEO), ('audio', AUDIO)):
                if content[format_type]:
                    assert 1 in segments[format_number]
                    _assert_written_before_end(segments[format_number])

    @mock_time
    def test_layout(self, logger, filename):
        _download(logger, filename, _profile())
        with open(filename + '.fmtinfo.json', encoding='utf-8') as f:
            assert f.read() == (
                '{\n'
                f'    "video": {VIDEO},\n'
                f'    "audio": {AUDIO},\n'
                '    "deep_rewind_from_frag_1": true\n'
                '}\n')

    @mock_time
    def test_from_segment_zero(self, logger, filename):
        # The whole stream is available: the download starts from segment 0 without deep rewind
        writes = _download(logger, filename, _profile(
            FromSegmentZeroProfile, start_segment_number=0, advertised_min_segment=0))

        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, False)
        assert len(writes) <= 2
        for content, segments in writes:
            assert content['deep_rewind_from_frag_1'] is False
            for format_segments in segments.values():
                _assert_written_before_end(format_segments)

    @mock_time
    def test_server_refuses_rewind(self, logger, filename):
        # Deep rewind gives up, so the download starts from the live edge
        writes = _download(logger, filename, _profile(ignore_rewind=True))

        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, False)
        # Written when deep rewind gave up, not at the end of the download
        assert len(writes) == 1
        for format_segments in writes[0][1].values():
            assert min(format_segments) == 7
            _assert_written_before_end(format_segments, total=TOTAL_SEGMENTS - 6)

    @mock_time
    def test_formats_downloaded_one_after_another(self, logger, filename):
        # Post-live, with the video and audio formats from different clients: they are downloaded one after another.
        # The video is written as soon as it is known, and the file is rewritten when the audio is known.
        info_dict = _info_dict(
            filename, live_status='post_live',
            video_kwargs={'client_name': 'web'}, audio_kwargs={'client_name': 'mweb'})
        writes = _download(logger, filename, _profile(all_available=True), info_dict=info_dict)

        assert [content for content, _ in writes] == [_fmtinfo(VIDEO, None, True), _fmtinfo(VIDEO, AUDIO, True)]
        video_write_segments = writes[0][1]
        assert 1 in video_write_segments[VIDEO]
        assert AUDIO not in video_write_segments
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, True)

    @mock_time
    def test_overwrites_existing_file(self, logger, filename):
        with open(filename + '.fmtinfo.json', 'w', encoding='utf-8') as f:
            f.write('old content that is not json')
        _download(logger, filename, _profile())

        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, True)
        assert [f for f in os.listdir(os.path.dirname(filename)) if f.endswith('.tmp')] == []

    @mock_time
    def test_written_next_to_final_output(self, logger, filename):
        # With --paths temp:, the formats are downloaded in the temporary folder
        # but the format info file goes next to the final output file
        home, name = os.path.split(filename)
        temp_filename = os.path.join(home, 'temp', name)
        os.makedirs(os.path.dirname(temp_filename))
        _download(logger, temp_filename, _profile(), info_dict=_info_dict(temp_filename, output_filename=filename))

        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, True)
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

    @mock_time
    def test_deep_rewind_messages_without_live_from_start(self, logger, filename):
        _download(logger, filename, _profile(), info_dict=_info_dict(filename, is_from_start=False))

        messages = [call.args[0] for method in (logger.debug, logger.info, logger.warning) for call in method.call_args_list]
        assert any(msg.endswith('Enabled broadcast deep rewind. This feature is under development and experimental. '
                                'Unexpected behavior may occur and the integrity of the downloaded files cannot be guaranteed.')
                   for msg in messages)
        assert (
            '[download] Deep rewind will download any part of the stream skipped after the download starts; '
            'pass --live-from-start to download the stream from the beginning') in messages
        assert not any('has no effect' in msg for msg in messages)


def _sequence(first, last):
    def segment(number):
        return Segment(segment_id=str(number), sequence_number=number)
    return Sequence(sequence_id=str(first), first_segments=[segment(first)], last_segments=[segment(last)])


def _writer(sequences):
    return types.SimpleNamespace(state=types.SimpleNamespace(sequences=list(sequences)))


VIDEO_FORMAT = {'display_name': str(VIDEO), 'format_id': DEFAULT_VIDEO_FORMAT}
AUDIO_FORMAT = {'display_name': str(AUDIO), 'format_id': DEFAULT_AUDIO_FORMAT}


def _session(video_sequences=None, audio_sequences=None, gave_up=False, fmtinfo=None):
    # A deep rewind session with format writers that have finished the given sequences.
    # A format is not downloaded in the session if its sequences are None.
    session = SabrFdSession.__new__(SabrFdSession)
    session.video_format = VIDEO_FORMAT if video_sequences is not None else None
    session.audio_format = AUDIO_FORMAT if audio_sequences is not None else None
    session.writers = {}
    session._fmtinfo_pending_formats = {}
    for format_type, fmt, sequences in (
            ('video', session.video_format, video_sequences), ('audio', session.audio_format, audio_sequences)):
        if fmt:
            session.writers[fmt['display_name']] = _writer(sequences)
            session._fmtinfo_pending_formats[format_type] = fmt
    session.stream = types.SimpleNamespace(deep_rewind_gave_up=gave_up)
    session.fmtinfo = fmtinfo
    return session


class TestFormatFromFrag1:
    @pytest.mark.parametrize('sequences, gave_up, finished, expected', [
        ([_sequence(1, 3)], False, False, True),
        ([_sequence(0, 3)], False, False, False),
        # the earliest sequence counts, not the first one created
        ([_sequence(20617, 20618), _sequence(1, 3)], False, False, True),
        # deep rewind may still download segment 1
        ([_sequence(20617, 20618)], False, False, None),
        ([], False, False, None),
        ([_sequence(20617, 20618)], True, False, False),
        ([], True, False, False),
        ([_sequence(20617, 20700)], False, True, False),
        ([], False, True, False),
        ([_sequence(1, 50)], False, True, True),
    ], ids=[
        'from 1', 'from 0', 'rewound after live edge', 'live edge only', 'nothing yet',
        'gave up at live edge', 'gave up without segments', 'finished at live edge', 'finished without segments',
        'finished from 1'])
    def test_format_from_frag_1(self, sequences, gave_up, finished, expected):
        session = _session(video_sequences=sequences, gave_up=gave_up)
        assert session._format_from_frag_1(VIDEO_FORMAT, finished=finished) is expected


class TestUpdateFmtinfo:
    @pytest.fixture
    def fmtinfo(self, filename):
        return SabrFmtinfoFile(mock.MagicMock(), filename + '.fmtinfo.json')

    def test_video_then_audio(self, filename, fmtinfo):
        session = _session([_sequence(20617, 20618), _sequence(1, 3)], [_sequence(20617, 20618)], fmtinfo=fmtinfo)
        session._update_fmtinfo()
        # The audio may still be rewound to segment 1
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, None, True)

        session.writers[AUDIO_FORMAT['display_name']].state.sequences.append(_sequence(1, 3))
        session._update_fmtinfo()
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, True)
        assert fmtinfo.fd.to_screen.call_count == 2

    def test_audio_not_from_frag_1(self, filename, fmtinfo):
        session = _session([_sequence(1, 3)], [_sequence(20617, 20618)], fmtinfo=fmtinfo)
        session._update_fmtinfo()
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, None, True)

        session._update_fmtinfo(finished=True)
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, False)

    def test_both_known_at_once(self, filename, fmtinfo):
        # Written once with both formats, e.g. when resuming a download
        session = _session([_sequence(1, 3)], [_sequence(0, 3)], fmtinfo=fmtinfo)
        session._update_fmtinfo()
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, False)
        assert fmtinfo.fd.to_screen.call_count == 1

    def test_not_rewritten_once_known(self, filename, fmtinfo):
        session = _session([_sequence(1, 3)], [_sequence(1, 3)], fmtinfo=fmtinfo)
        session._update_fmtinfo()
        session._update_fmtinfo()
        session._update_fmtinfo(finished=True)
        assert fmtinfo.fd.to_screen.call_count == 1

    def test_nothing_known(self, filename, fmtinfo):
        _session([_sequence(20617, 20618)], [], fmtinfo=fmtinfo)._update_fmtinfo()
        assert not os.path.exists(filename + '.fmtinfo.json')

    def test_sessions_share_the_file(self, filename, fmtinfo):
        # Formats from different clients are downloaded in sessions one after another
        _session(video_sequences=[_sequence(1, 50)], fmtinfo=fmtinfo)._update_fmtinfo(finished=True)
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, None, True)
        _session(audio_sequences=[_sequence(1, 3)], fmtinfo=fmtinfo)._update_fmtinfo()
        assert _read_fmtinfo(filename) == _fmtinfo(VIDEO, AUDIO, True)

    def test_audio_only(self, filename, fmtinfo):
        _session(audio_sequences=[_sequence(1, 3)], fmtinfo=fmtinfo)._update_fmtinfo()
        assert _read_fmtinfo(filename) == _fmtinfo(None, AUDIO, True)


class TestFmtinfoFilename:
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
