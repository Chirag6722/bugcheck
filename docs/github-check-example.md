# Example: the summary of the GitHub check

Our own FIFO with its weak tests. The program made the part below the line. The results are the ones that
`tests/test_command.py` expects from a real run. We have not seen this page on GitHub yet.

---

## bugcheck: 2 noticed, 2 not noticed on the pin, 1 not noticed

This is about the 5 outputs of <code>fifo</code> in <code>rtl&#47;fifo&#46;v</code>, and only about the command <code>pytest tb&#47;weak</code>. **Other tests of this project may notice more.**

| Output | Result | What happened |
|---|---|---|
| <code>nearly&#95;full</code> | **not noticed by this command** | bugcheck changed it, and the command still passed: flipped, stuck at 0, stuck at 1 |
| <code>full</code> | **not noticed on the pin** | bugcheck changed only the pin, and the command still passed: flipped, stuck at 0, stuck at 1. <code>the tests pass if only the pin is wrong&#46; If the design uses the wrong value too&#44; a test fails</code>. Let a test read this pin and compare it with the right value. If the design checks this signal itself, or if nobody uses this pin, you can leave it. |
| <code>empty</code> | **not noticed on the pin** | bugcheck changed only the pin, and the command still passed: flipped, stuck at 0, stuck at 1. <code>the tests pass if only the pin is wrong&#46; If the design uses the wrong value too&#44; a test fails</code>. Let a test read this pin and compare it with the right value. If the design checks this signal itself, or if nobody uses this pin, you can leave it. |
| <code>dout</code> | noticed | The command failed, as it should: flipped, stuck at 0, stuck at 1 |
| <code>count</code> | noticed | The command failed, as it should: flipped, stuck at 0, stuck at 1 |

If you add a check, take the right value from the description of the design, and not from the design file. If you copy it from there, the test also accepts the mistakes of the design.

This can be older than this change. bugcheck did not compare.

"Noticed" means only these breaks. Smaller mistakes can still slip through.

bugcheck changed one output at a time, in a copy of the project. It ran each break that the command did not notice a second time, alone, and a miss only at the pin a third time, with another random seed. It does not repeat the noticed ones, so tests with random values can give another result next time.
