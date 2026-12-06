"""Checks that a generated picture still carries its C2PA manifest. TypeScript: `@fadenstack/provenance`
`markers/imageGuard.ts`. .NET: `ImageMarks`.

PARITY: `inspect_image` looks for the byte strings `jumb` and `c2pa`, `x:xmpmeta` and `<?xpacket` anywhere in the bytes, as
TypeScript does. The .NET SDK's `ImageMarks.Read` reads the structure of a PNG, JPEG or WebP file instead (chunks, segments), so
it also finds nothing in a format it does not know, and a picture with those strings in its pixel data is a mark here and not
there. The two can differ for a picture the host re-encoded in an odd way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from fadenstack.client import TRAINED_ALGORITHMIC_MEDIA, MarkLayer, ReasonCode
from fadenstack.provenance.content import index_of_ascii, is_image
from fadenstack.provenance.types import MarkOutcome, PlacedContent, ProvenanceRecord, SinkInfo

__all__ = ["ImageMarks", "ImageProvenanceGuard", "inspect_image"]


@dataclass(frozen=True, slots=True)
class ImageMarks:
    """What a picture's bytes carry of its provenance."""

    c2pa: bool
    """A C2PA manifest store: a JUMBF box labelled `c2pa` (JPEG APP11, PNG `caBX`, WebP `C2PA`)."""
    xmp: bool
    """An XMP packet."""
    trained_algorithmic_media: bool
    """The XMP names the IPTC source type for a picture a model made. TypeScript: `trainedAlgorithmicMedia`."""


def inspect_image(data: bytes) -> ImageMarks:
    """Looks at a picture's bytes for its C2PA manifest and its XMP packet, without parsing either: a JUMBF superbox (`jumb`)
    with a `c2pa` label, and an XMP packet (`x:xmpmeta`). Enough to tell whether a host re-encoded a picture and dropped them;
    checking the signature is the detector's work."""
    jumbf = index_of_ascii(data, "jumb")
    c2pa = jumbf >= 0 and index_of_ascii(data, "c2pa", max(0, jumbf - 64)) >= 0
    xmp_at = index_of_ascii(data, "x:xmpmeta")
    xmp = xmp_at >= 0 or index_of_ascii(data, "<?xpacket") >= 0
    source = TRAINED_ALGORITHMIC_MEDIA[TRAINED_ALGORITHMIC_MEDIA.rfind("/") + 1 :]
    return ImageMarks(c2pa=c2pa, xmp=xmp, trained_algorithmic_media=xmp and index_of_ascii(data, source) >= 0)


_C2PA: Final = "c2pa"


class ImageProvenanceGuard:
    """Checks that a generated picture still carries its C2PA manifest (and XMP) as it is placed, and after, where the host gives
    the bytes back: the server marks pictures as it makes them, and a host that re-encodes a picture (a canvas, an editor's
    compression) drops them. Then it records `stripped-by-host`. It never changes the bytes: a picture is placed as the same
    bytes, so the marks it came with stay. Its method is `c2pa`."""

    name: str = "image-guard"
    layer: MarkLayer = MarkLayer.METADATA
    carrier: bool = True

    def supports(self, sink: SinkInfo, media_type: str) -> bool:
        return is_image(media_type)

    async def attach(self, placed: PlacedContent, record: ProvenanceRecord) -> MarkOutcome:
        if not isinstance(placed.content, bytes):
            return MarkOutcome(applied=False, method=_C2PA, detail="no bytes")
        given = inspect_image(placed.content)
        if not given.c2pa:
            return MarkOutcome(
                applied=False,
                method=_C2PA,
                reason=ReasonCode.STRIPPED_BY_HOST,
                detail="no C2PA manifest before it was placed; XMP there"
                if given.xmp
                else "no C2PA manifest or XMP before it was placed",
            )
        back = await placed.read_back()
        if not isinstance(back, bytes):
            return MarkOutcome(
                applied=True,
                method=_C2PA,
                verified=False,
                detail="c2pa, xmp; not read back" if given.xmp else "c2pa; not read back",
            )
        after = inspect_image(back)
        if after.c2pa:
            return MarkOutcome(applied=True, method=_C2PA, verified=True, detail="c2pa, xmp" if after.xmp else "c2pa")
        return MarkOutcome(
            applied=False,
            method=_C2PA,
            reason=ReasonCode.STRIPPED_BY_HOST,
            detail="the host kept XMP and dropped C2PA" if after.xmp else "the host re-encoded the picture",
        )
