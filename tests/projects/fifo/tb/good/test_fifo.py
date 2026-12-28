"""Good tests: every output is compared with a model on every clock."""

import os
import random
from collections import deque

import cocotb
import cocotb_test.simulator
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge


@cocotb.test()
async def random_traffic(dut):
    cocotb.start_soon(Clock(dut.clk, 10, units="ns").start())
    dut.rst.value, dut.push.value, dut.pop.value, dut.din.value = 1, 0, 0, 0
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst.value = 0

    stored, last_out = deque(), 0
    for _ in range(300):
        push, pop, value = random.random() < 0.6, random.random() < 0.5, random.randrange(256)
        dut.push.value, dut.pop.value, dut.din.value = push, pop, value
        await FallingEdge(dut.clk)
        was_full, was_empty = len(stored) == 4, not stored
        if pop and not was_empty:
            last_out = stored.popleft()
        if push and not was_full:
            stored.append(value)
        assert dut.dout.value == last_out
        assert dut.count.value == len(stored)
        assert dut.full.value == (len(stored) == 4)
        assert dut.empty.value == (not stored)
        assert dut.nearly_full.value == (len(stored) >= 3)


def test_fifo():
    here = os.path.dirname(os.path.abspath(__file__))
    cocotb_test.simulator.run(
        python_search=[here],
        verilog_sources=[os.path.join(here, "..", "..", "rtl", "fifo.v")],
        toplevel="fifo",
        module="test_fifo",
        sim_build=os.path.join(here, "sim_build"),
    )
