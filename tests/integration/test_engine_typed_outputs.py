"""Integration tests for engine typed outputs.

Tests that engine outputs conform to the strongly typed pipeline interfaces.
"""

from dalston.common.pipeline_types import (
    AlignmentMethod,
    AlignmentResponse,
    AudioMedia,
    DiarizationResponse,
    PreparationResponse,
    Segment,
    SpeakerTurn,
    TimestampGranularity,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
    Word,
)
from dalston.engine_sdk.context import BatchTaskContext
from dalston.engine_sdk.types import TaskRequest


def _ctx(task_request: TaskRequest) -> BatchTaskContext:
    return BatchTaskContext(
        engine_id="test-engine_id",
        instance="test-instance",
        task_id=task_request.task_id,
        job_id=task_request.job_id,
        stage=task_request.stage,
    )


class TestOutputValidation:
    """Tests for output validation against pipeline interface spec.

    These tests verify that the typed output models work correctly
    without requiring any external dependencies.
    """

    def test_transcript_validates_correctly(self):
        """Test Transcript validates against the spec."""
        output = Transcript(
            segments=[
                TranscriptSegment(
                    start=0.0,
                    end=5.0,
                    text="Test segment",
                    words=[
                        TranscriptWord(
                            text="Test",
                            start=0.0,
                            end=2.5,
                            confidence=0.95,
                        ),
                        TranscriptWord(
                            text="segment", start=2.5, end=5.0, confidence=0.97
                        ),
                    ],
                )
            ],
            text="Test segment",
            language="en",
            language_confidence=0.98,
            duration=5.0,
            timestamp_granularity=TimestampGranularity.WORD,
            alignment_method=AlignmentMethod.ATTENTION,
            engine_id="faster-whisper",
            warnings=[],
        )

        # Should serialize without errors
        data = output.model_dump(mode="json")
        assert data["language"] == "en"
        assert data["timestamp_granularity"] == "word"
        assert data["alignment_method"] == "attention"

    def test_align_output_validates_correctly(self):
        """Test AlignmentResponse validates against the spec."""
        output = AlignmentResponse(
            segments=[
                Segment(
                    start=0.0,
                    end=5.0,
                    text="Aligned text",
                    words=[
                        Word(
                            text="Aligned",
                            start=0.0,
                            end=2.5,
                            confidence=0.95,
                            alignment_method=AlignmentMethod.PHONEME_WAV2VEC,
                        ),
                    ],
                )
            ],
            text="Aligned text",
            language="en",
            word_timestamps=True,
            alignment_confidence=0.92,
            unaligned_words=[],
            unaligned_ratio=0.0,
            granularity_achieved=TimestampGranularity.WORD,
            engine_id="phoneme-align",
        )

        data = output.model_dump(mode="json")
        assert data["word_timestamps"] is True
        assert data["granularity_achieved"] == "word"

    def test_diarize_output_validates_correctly(self):
        """Test DiarizationResponse validates against the spec."""
        output = DiarizationResponse(
            turns=[
                SpeakerTurn(
                    speaker="SPEAKER_00",
                    start=0.0,
                    end=5.0,
                    confidence=0.95,
                ),
                SpeakerTurn(
                    speaker="SPEAKER_01",
                    start=5.0,
                    end=10.0,
                    confidence=0.92,
                    overlapping_speakers=["SPEAKER_00"],
                ),
            ],
            speakers=["SPEAKER_00", "SPEAKER_01"],
            num_speakers=2,
            overlap_duration=0.5,
            overlap_ratio=0.05,
            engine_id="pyannote-4.0",
        )

        data = output.model_dump(mode="json")
        assert data["num_speakers"] == 2
        assert len(data["turns"]) == 2
        assert data["turns"][1]["overlapping_speakers"] == ["SPEAKER_00"]

    def test_prepare_output_validates_correctly(self):
        """Test PreparationResponse validates against the spec."""
        output = PreparationResponse(
            channel_files=[
                AudioMedia(
                    artifact_id="task-prepare:prepared_audio",
                    format="wav",
                    duration=60.5,
                    sample_rate=16000,
                    channels=1,
                    bit_depth=16,
                )
            ],
            split_channels=False,
            engine_id="audio-prepare",
        )

        data = output.model_dump(mode="json")
        assert len(data["channel_files"]) == 1
        assert data["channel_files"][0]["duration"] == 60.5
        assert data["channel_files"][0]["sample_rate"] == 16000
        assert data["channel_files"][0]["format"] == "wav"

    def test_transcript_roundtrip(self):
        """Test Transcript can be serialized and deserialized."""
        original = Transcript(
            segments=[
                TranscriptSegment(
                    start=0.0,
                    end=5.0,
                    text="Hello world",
                    words=[
                        TranscriptWord(
                            text="Hello", start=0.0, end=2.5, confidence=0.95
                        ),
                        TranscriptWord(
                            text="world", start=2.5, end=5.0, confidence=0.97
                        ),
                    ],
                )
            ],
            text="Hello world",
            language="en",
            language_confidence=0.98,
            timestamp_granularity=TimestampGranularity.WORD,
            engine_id="faster-whisper",
        )

        # Serialize to dict (as would be stored in Redis/JSON)
        data = original.model_dump(mode="json")

        # Deserialize back
        restored = Transcript.model_validate(data)

        assert restored.text == original.text
        assert restored.language == original.language
        assert len(restored.segments) == 1
        assert len(restored.segments[0].words) == 2
        assert restored.segments[0].words[0].text == "Hello"
