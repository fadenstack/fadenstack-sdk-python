"""The attachment, its transcript form, and the check of a picture's first bytes. Added for the port. The picture cases take their
expected values from the TypeScript tests of `checkPicture` and `pictureTypeOf` (`packages/ui/test/pictureRefused.test.ts`, "the
check of a picture's first bytes"); the rest follows the TypeScript source branch by branch.
"""

from __future__ import annotations

import base64
from dataclasses import FrozenInstanceError

import pytest

from fadenstack.agents.attachments import (
    CheckedPicture,
    MessageAttachment,
    PictureProblem,
    PictureType,
    RefusedPicture,
    attachment_data,
    check_picture,
    is_picture,
    picture_type_of,
)


def b64(*values: int) -> str:
    return base64.b64encode(bytes(values)).decode("ascii")


PNG_BYTES = (0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0, 0, 0, 0)
JPEG_BYTES = (0xFF, 0xD8, 0xFF, 0xE0, 0, 0x10, 0x4A, 0x46)
GIF87_BYTES = (*b"GIF87a", 1, 0)
GIF89_BYTES = (*b"GIF89a", 1, 0)
WEBP_BYTES = (0x52, 0x49, 0x46, 0x46, 1, 2, 3, 4, 0x57, 0x45, 0x42, 0x50)
BMP_BYTES = (0x42, 0x4D, 0x36, 0, 0, 0, 0, 0)

PNG = f"data:image/png;base64,{b64(*PNG_BYTES)}"
JPEG = f"data:image/jpeg;base64,{b64(*JPEG_BYTES)}"
GIF87 = f"data:image/gif;base64,{b64(*GIF87_BYTES)}"
GIF89 = f"data:image/gif;base64,{b64(*GIF89_BYTES)}"
WEBP = f"data:image/webp;base64,{b64(*WEBP_BYTES)}"
BMP = f"data:image/bmp;base64,{b64(*BMP_BYTES)}"
TEXT = f"data:image/png;base64,{base64.b64encode(b'this is not a picture').decode('ascii')}"


# ---- the check of a picture's first bytes (TypeScript: pictureRefused.test.ts) ----------------------------------------------


@pytest.mark.parametrize(
    ("url", "media_type"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF87, "image/gif"), (GIF89, "image/gif"), (WEBP, "image/webp")],
)
def test_knows_png_jpeg_gif87a_gif89a_and_webp(url: str, media_type: str) -> None:
    checked = check_picture(url)
    assert isinstance(checked, CheckedPicture)
    assert checked.ok is True
    assert checked.media_type == media_type
    assert checked.media_type is PictureType(media_type)


@pytest.mark.parametrize("url", [BMP, TEXT])
def test_nothing_else_passes(url: str) -> None:
    assert check_picture(url) == RefusedPicture(PictureProblem.TYPE)
    assert check_picture(url).ok is False


def test_a_riff_that_is_not_webp_is_no_picture() -> None:
    assert picture_type_of(bytes([0x52, 0x49, 0x46, 0x46, 0, 0, 0, 0, 0x57, 0x41, 0x56, 0x45])) is None  # RIFF but WAVE


@pytest.mark.parametrize("url", ["", "data:image/png;base64,", "data:image/png,", "  "])
def test_refuses_empty_data_as_missing(url: str) -> None:
    assert check_picture(url) == RefusedPicture(PictureProblem.MISSING)


def test_goes_by_the_bytes_and_not_by_what_the_url_claims_and_says_so_in_the_url_it_hands_back() -> None:
    claimed = JPEG.replace("image/jpeg", "image/png")
    assert check_picture(claimed) == CheckedPicture(media_type=PictureType.JPEG, data_url=JPEG)
    percent = "data:image/jpeg,%89PNG%0D%0A%1A%0A%00%00"
    checked = check_picture(percent)
    assert isinstance(checked, CheckedPicture)
    assert checked.media_type == PictureType.PNG
    assert checked.data_url == f"data:image/png;base64,{b64(0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0, 0)}"


# ---- added for the port -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (bytes(PNG_BYTES), PictureType.PNG),
        (bytes(PNG_BYTES[:8]), PictureType.PNG),  # the whole signature is enough
        (bytes(PNG_BYTES[:7]), None),  # one byte short
        (bytes([0xFF, 0xD8, 0xFF]), PictureType.JPEG),
        (bytes([0xFF, 0xD8]), None),
        (b"GIF87a", PictureType.GIF),
        (b"GIF89a", PictureType.GIF),
        (b"GIF88a", None),  # no such version
        (b"GIF89b", None),
        (b"GIF89", None),  # too short to carry the version's last letter
        (b"GIF8", None),
        (bytes(WEBP_BYTES), PictureType.WEBP),
        (bytes(WEBP_BYTES[:11]), None),  # "WEBP" cut short
        (bytes(WEBP_BYTES[:4]), None),
        (bytes(BMP_BYTES), None),
        (b"", None),
    ],
)
def test_picture_type_of(data: bytes, expected: PictureType | None) -> None:
    assert picture_type_of(data) == expected


def test_the_picture_types_have_the_gateways_values() -> None:
    assert [t.value for t in PictureType] == ["image/png", "image/jpeg", "image/webp", "image/gif"]
    assert [p.value for p in PictureProblem] == ["missing", "type"]


def test_the_scheme_and_the_base64_flag_are_read_in_any_case_and_white_space_in_the_data_is_dropped() -> None:
    spaced = b64(*PNG_BYTES)
    url = f"  DATA:Image/PNG;BASE64,{spaced[:8]}\n {spaced[8:]}\t "
    checked = check_picture(url)
    assert isinstance(checked, CheckedPicture)
    assert checked.data_url == f"data:image/png;base64,{spaced}"


def test_only_the_first_bytes_are_decoded_and_the_rest_is_handed_back_as_it_was() -> None:
    long_data = b64(*PNG_BYTES) + "A" * 100  # the tail is not checked
    checked = check_picture(f"data:image/png;base64,{long_data}")
    assert isinstance(checked, CheckedPicture)
    assert checked.data_url == f"data:image/png;base64,{long_data}"


@pytest.mark.parametrize(
    "url",
    [
        "not a data url",
        "image/png;base64,AAAA",
        "data:image/png;base64",  # no comma
    ],
)
def test_text_that_is_no_data_url_is_a_type_refusal(url: str) -> None:
    assert check_picture(url) == RefusedPicture(PictureProblem.TYPE)


@pytest.mark.parametrize(
    "url",
    [
        "data:image/png;base64,!!!!",  # not in the alphabet
        "data:image/png;base64,AB=A",  # padding inside
        "data:image/png;base64,A===",
        "data:image/png;base64," + chr(0xE4) + "AAA",  # not ASCII
    ],
)
def test_data_that_is_not_base64_is_a_type_refusal(url: str) -> None:
    assert check_picture(url) == RefusedPicture(PictureProblem.TYPE)


def test_base64_shorter_than_one_group_holds_no_bytes_and_is_missing() -> None:
    assert check_picture("data:image/png;base64,AB") == RefusedPicture(PictureProblem.MISSING)


def test_percent_data_takes_a_byte_from_each_character_below_256_and_refuses_the_rest() -> None:
    assert check_picture("data:,%FF%D8%FF") == CheckedPicture(
        media_type=PictureType.JPEG, data_url=f"data:image/jpeg;base64,{b64(0xFF, 0xD8, 0xFF)}"
    )
    # A "%" that does not start two hex digits is a byte of its own (0x25); so is a character below U+0100.
    assert check_picture("data:,%ZZ") == RefusedPicture(PictureProblem.TYPE)
    jpeg = CheckedPicture(media_type=PictureType.JPEG, data_url=f"data:image/jpeg;base64,{b64(0xFF, 0xD8, 0xFF)}")
    assert check_picture("data:," + chr(0xFF) + chr(0xD8) + "%FF") == jpeg
    assert check_picture("data:,%FF" + chr(0x100)) == RefusedPicture(PictureProblem.TYPE)  # not a byte
    assert check_picture("data:,%FF%D8%F") == RefusedPicture(PictureProblem.TYPE)  # a lone "%F" is two plain bytes


def test_a_data_url_may_carry_parameters_before_the_data() -> None:
    checked = check_picture(f"data:image/png;charset=x;base64,{b64(*PNG_BYTES)}")
    assert isinstance(checked, CheckedPicture)
    assert checked.media_type == PictureType.PNG


# ---- the attachment ---------------------------------------------------------------------------------------------------------


def test_is_picture_goes_by_the_media_type() -> None:
    assert is_picture(MessageAttachment(title="t", content="c", media_type="image/png")) is True
    assert is_picture(MessageAttachment(title="t", content="c", media_type="image/")) is True
    assert is_picture(MessageAttachment(title="t", content="c", media_type="text/markdown")) is False
    assert is_picture(MessageAttachment(title="t", content="c", media_type="Image/png")) is False  # compared as it is
    assert is_picture(MessageAttachment(title="t", content="c")) is False


def test_an_attachment_is_a_frozen_value_with_its_optional_fields_left_out() -> None:
    a = MessageAttachment(title="Selection", content="text")
    assert (a.source, a.kind, a.reference, a.media_type) == (None, None, None, None)
    with pytest.raises(FrozenInstanceError):
        a.title = "x"  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]


def test_the_transcript_form_has_snake_case_keys_and_markdown_by_default() -> None:
    assert attachment_data(MessageAttachment(title="Selection", content="text")) == {
        "title": "Selection",
        "content": "text",
        "media_type": "text/markdown",
    }


def test_the_transcript_form_keeps_what_is_set_and_nothing_else() -> None:
    full = MessageAttachment(
        title="Sheet1!A1:D20", content="a|b", source="excel", kind="range", reference="r-1", media_type="text/csv"
    )
    assert attachment_data(full) == {
        "title": "Sheet1!A1:D20",
        "content": "a|b",
        "media_type": "text/csv",
        "source": "excel",
        "kind": "range",
        "reference": "r-1",
    }
    # An empty text is kept: only a missing one is left out.
    assert attachment_data(MessageAttachment(title="", content="", source="", media_type="")) == {
        "title": "",
        "content": "",
        "media_type": "",
        "source": "",
    }
