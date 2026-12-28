# Example: the summary of the GitHub check

Our own FIFO with its weak tests. The program made the part below the line. The results are the ones that
`tests/test_command.py` expects from a real run. We have not seen this page on GitHub yet.

---

## bugcheck: 2 noticed, 1 not noticed, 2 can't tell

This is about the 5 outputs of <code>fifo</code> in <code>rtl&#47;fifo&#46;v</code>, and only about the command <code>pytest tb&#47;weak</code>. **Other tests of this project may notice more.**

| Output | Result | What happened |
|---|---|---|
| <code>nearly&#95;full</code> | **not noticed by this command** | bugcheck changed it, and the command still passed: flipped, stuck at 0, stuck at 1 |
| <code>full</code> | can't tell | Not clear (flipped, stuck at 0, stuck at 1): <code>noticed only when the design itself also saw the wrong value</code> |
| <code>empty</code> | can't tell | Not clear (flipped, stuck at 0, stuck at 1): <code>noticed only when the design itself also saw the wrong value</code> |
| <code>dout</code> | noticed | The command failed, as it should: flipped, stuck at 0, stuck at 1 |
| <code>count</code> | noticed | The command failed, as it should: flipped, stuck at 0, stuck at 1 |

This can be older than this change. bugcheck did not compare.

"Noticed" means only these breaks. Smaller mistakes can still slip through.

bugcheck changed one output at a time, in a copy of the project. It ran each break that the command did not notice a second time, alone. It does not repeat the noticed ones, so tests with random values can give another result next time.
