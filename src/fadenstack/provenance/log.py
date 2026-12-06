"""What the provenance module logs: tool, marker and argument names, counts and error types -- never the content that was placed,
a record's text or a signature. Event ids 4000-4099, the .NET SDK's. TypeScript: `@fadenstack/provenance` has no `log.ts`; the
events are .NET's `Fadenstack.Provenance/Log.cs` (`Fadenstack.Provenance.Log`).

PARITY: the texts of 4002 and 4010 are .NET's; 4002 names `IProvenance.PlaceAsync`, which is `Provenance.place` here (the message
is kept as .NET words it, because one dashboard reads both SDKs' logs).
"""

from __future__ import annotations

from typing import Final

from fadenstack.client.logging import LogLevel, define_log

__all__ = ["PROVENANCE_LOG_CATEGORY", "ProvenanceLog"]

PROVENANCE_LOG_CATEGORY: Final = "Fadenstack.Provenance"
"""The category of everything the provenance module logs."""


class ProvenanceLog:
    """What the provenance module logs. .NET: `Log` (`PolicyUnavailable` is `POLICY_UNAVAILABLE`)."""

    POLICY_UNAVAILABLE: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4000,
        "PolicyUnavailable",
        LogLevel.WARNING,
        "The provenance policy could not be read ({ErrorType}); the last known or the default applies",
    )
    THRESHOLD_IGNORED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4001,
        "ThresholdIgnored",
        LogLevel.WARNING,
        "A short-text threshold of {Tokens} tokens would loosen the policy's {PolicyTokens}; ignored",
    )
    NOT_PLACED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4002,
        "NotPlaced",
        LogLevel.WARNING,
        "Tool {Tool} declares {Arguments} as content for people and did not place it through IProvenance.PlaceAsync",
    )
    UNMARKED_NOT_REPORTED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4003,
        "UnmarkedNotReported",
        LogLevel.WARNING,
        "The unmarked content of {Tool} was not reported ({ErrorType})",
    )
    FAILURE_NOT_RECORDED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4004,
        "FailureNotRecorded",
        LogLevel.WARNING,
        "The failed placement by {Tool} was not recorded ({ErrorType})",
    )
    CLASSIFIER_FAILED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4005,
        "ClassifierFailed",
        LogLevel.WARNING,
        "The edit classifier failed ({ErrorType}); the declared kind stays",
    )
    MARKER_FAILED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4006,
        "MarkerFailed",
        LogLevel.WARNING,
        "The marker {Marker} failed to say what it supports ({ErrorType})",
    )
    RECORD_NOT_SIGNED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4007,
        "RecordNotSigned",
        LogLevel.WARNING,
        "The record of a placement by {Tool} was not signed ({ErrorType})",
    )
    PLACEMENT_NOT_REPORTED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4008,
        "PlacementNotReported",
        LogLevel.WARNING,
        "The placement by {Tool} was not reported ({ErrorType})",
    )
    OBSERVER_FAILED: Final = define_log(
        PROVENANCE_LOG_CATEGORY, 4009, "ObserverFailed", LogLevel.WARNING, "A placement observer failed ({ErrorType})"
    )
    RECORD_ID_REJECTED: Final = define_log(
        PROVENANCE_LOG_CATEGORY,
        4010,
        "RecordIdRejected",
        LogLevel.WARNING,
        "A kept provenance record was skipped: its id is not a GUID",
    )
