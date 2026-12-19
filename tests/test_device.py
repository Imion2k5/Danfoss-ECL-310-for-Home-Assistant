"""Tests for the device layer: decoding, block planning, reading and writing.

Background
----------
The ECL 310 serves its values as 16-bit Modbus registers. Temperatures are
two's-complement (an outdoor temperature of -5.00 °C arrives as 65036), energy
meters span two registers with the high word first, and the controller answers
one request at a time - so reading neighbouring registers as one block matters
for how long a poll takes. These tests pin down exactly that behaviour.
"""

from __future__ import annotations

from modbus_connection import ModbusTimeoutError
import pytest

from custom_components.danfoss_ecl310.const import MAX_BLOCK_LENGTH
from custom_components.danfoss_ecl310.device import (
    HOLDING,
    INPUT,
    DanfossEcl310,
    RegisterRef,
    build_register_refs,
    decode_signed,
    decode_words,
    encode_signed,
    plan_block_reads,
)
from custom_components.danfoss_ecl310.safety import ApplicationIdentity


@pytest.fixture
def unit(controller):
    """The simulated controller, used directly without Home Assistant."""
    return controller


# --- decoding --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "value"),
    [(0, 0), (2350, 2350), (0x7FFF, 32767), (0x8000, -32768), (0xFFFF, -1), (65036, -500)],
)
def test_decode_signed(word: int, value: int) -> None:
    """A register above 0x7FFF is a negative temperature."""
    assert decode_signed(word) == value


@pytest.mark.parametrize("value", [-32768, -500, -1, 0, 1, 32767])
def test_encode_signed_round_trips(value: int) -> None:
    """Writing a negative setpoint encodes it the way the controller reads it."""
    word = encode_signed(value)
    assert 0 <= word <= 0xFFFF
    assert decode_signed(word) == value


def test_decode_words_32_bit_high_word_first() -> None:
    """Energy meters and the P330.7 serial number span two registers.

    The P330.7 test controller reported 4 and 61646, which its interface shows
    as serial number 323790.
    """
    assert decode_words([4, 61646]) == 323790
    assert decode_words([0x0001, 0x0000]) == 65536


def test_decode_words_signed() -> None:
    assert decode_words([0xFFFF], signed=True) == -1
    assert decode_words([0xFFFF], signed=False) == 65535
    assert decode_words([0xFFFF, 0xFFFE], signed=True) == -2
    assert decode_words([], signed=True) == 0


# --- register references ---------------------------------------------------------


def test_build_register_refs_defaults() -> None:
    """A config without ``type``/``signed``/``count`` is one unsigned holding register."""
    refs = build_register_refs(
        [
            {"key": "a", "addr": 10},
            {"key": "b", "addr": 20, "type": "input", "signed": True, "count": 2},
        ]
    )
    assert refs == [
        RegisterRef(key="a", address=10, space=HOLDING, signed=False, length=1),
        RegisterRef(key="b", address=20, space=INPUT, signed=True, length=2),
    ]


def test_build_register_refs_filters_by_key() -> None:
    configs = [{"key": "a", "addr": 1}, {"key": "b", "addr": 2}]
    assert [r.key for r in build_register_refs(configs, keys=["b"])] == ["b"]
    assert build_register_refs(configs, keys=[]) == []


# --- block planning --------------------------------------------------------------


def _ref(key: str, address: int, space: str = INPUT, length: int = 1) -> RegisterRef:
    return RegisterRef(key=key, address=address, space=space, length=length)


def test_contiguous_registers_become_one_block() -> None:
    refs = [_ref("c", 102), _ref("a", 100), _ref("b", 101)]
    blocks = plan_block_reads(refs)
    assert [(space, start, [r.key for r in block]) for space, start, block in blocks] == [
        (INPUT, 100, ["a", "b", "c"])
    ]


def test_gap_splits_blocks() -> None:
    blocks = plan_block_reads([_ref("a", 100), _ref("b", 102)])
    assert [start for _, start, _ in blocks] == [100, 102]


def test_spaces_are_never_mixed() -> None:
    """Input and holding registers with the same address are separate requests."""
    blocks = plan_block_reads([_ref("h", 100, HOLDING), _ref("i", 100, INPUT)])
    assert [(space, start) for space, start, _ in blocks] == [(INPUT, 100), (HOLDING, 100)]


def test_multi_register_value_counts_with_its_length() -> None:
    """A 32-bit value at 35 occupies 35 and 36, so 37 continues the block."""
    blocks = plan_block_reads([_ref("serial", 35, HOLDING, 2), _ref("addr", 37, HOLDING)])
    assert len(blocks) == 1
    blocks = plan_block_reads([_ref("serial", 35, HOLDING, 2), _ref("x", 36, HOLDING)])
    assert len(blocks) == 2


def test_block_length_is_capped() -> None:
    refs = [_ref(f"r{i}", 1000 + i) for i in range(MAX_BLOCK_LENGTH + 5)]
    blocks = plan_block_reads(refs)
    assert [len(block) for _, _, block in blocks] == [MAX_BLOCK_LENGTH, 5]


# --- reading ---------------------------------------------------------------------


async def test_read_group_batches_and_decodes(unit) -> None:
    unit.input[10200] = [encode_signed(-512), 2150, 4500]
    unit.holding[35] = [4, 61646]
    refs = [
        RegisterRef("outdoor", 10200, INPUT, signed=True),
        RegisterRef("room", 10201, INPUT, signed=True),
        RegisterRef("flow", 10202, INPUT, signed=True),
        RegisterRef("serial", 35, HOLDING, length=2),
    ]
    values = await DanfossEcl310(unit).async_read_group(refs)

    assert values == {"outdoor": -512, "room": 2150, "flow": 4500, "serial": 323790}
    # Three neighbouring temperatures in one request, the serial number in another.
    assert [(e.register_type, e.address, e.count) for e in unit.read_events] == [
        ("input", 10200, 3),
        ("holding", 35, 2),
    ]


async def test_failed_block_leaves_only_its_registers_empty(unit) -> None:
    """One register that does not answer must not blank every entity."""
    unit.input[100] = 7
    unit.fail_read(200, ModbusTimeoutError("no answer"), register_type="input")
    values = await DanfossEcl310(unit).async_read_group(
        [RegisterRef("ok", 100, INPUT), RegisterRef("bad", 200, INPUT)]
    )
    assert values == {"ok": 7, "bad": None}


async def test_nothing_answering_raises(unit) -> None:
    """A silent controller is an error, so the coordinator marks it unavailable."""
    unit.fail_requests(ModbusTimeoutError("down"))
    with pytest.raises(ModbusTimeoutError):
        await DanfossEcl310(unit).async_read_group([RegisterRef("x", 1, INPUT)])


async def test_short_answer_counts_as_missing(unit) -> None:
    device = DanfossEcl310(unit)
    device._unit = _ShortUnit(unit)
    values = await device.async_read_group(
        [RegisterRef("a", 1, INPUT), RegisterRef("b", 2, INPUT), RegisterRef("c", 10, HOLDING)]
    )
    assert values == {"a": None, "b": None, "c": 0}


class _ShortUnit:
    """Returns one register fewer than asked for on input reads."""

    def __init__(self, unit) -> None:
        self._unit = unit

    async def read_input_registers(self, address: int, count: int) -> list[int]:
        return [0] * (count - 1)

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        return await self._unit.read_holding_registers(address, count)


# --- writing ---------------------------------------------------------------------


async def test_write_value_encodes_negative_values(unit) -> None:
    await DanfossEcl310(unit).async_write_value(11076, -5)
    assert unit.holding[11076] == 0xFFFB


@pytest.mark.parametrize("value", [-32769, 32768, 70000])
async def test_write_value_refuses_values_outside_int16(unit, value: int) -> None:
    with pytest.raises(ValueError):
        await DanfossEcl310(unit).async_write_value(11179, value)
    assert 11179 not in unit.holding


async def test_write_verified_returns_what_the_controller_holds(unit) -> None:
    device = DanfossEcl310(unit)
    assert await device.async_write_verified(11179, 215) == 215

    # A controller that clamps the value: the read-back tells.
    unit.on_write(lambda event: unit.holding.__setitem__(event.address, 200))
    assert await device.async_write_verified(11179, 215) == 200


async def test_read_application(unit) -> None:
    unit.holding[2060] = 330
    unit.holding[2061] = 7
    assert await DanfossEcl310(unit).async_read_application() == ApplicationIdentity(330, 7)


async def test_read_application_raises_when_silent(unit) -> None:
    unit.fail_requests(ModbusTimeoutError("down"))
    with pytest.raises(ModbusTimeoutError):
        await DanfossEcl310(unit).async_read_application()
