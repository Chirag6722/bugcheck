# What is new in bugcheck

**To update,** type `git pull` in the folder `bugcheck`. If you use the check on GitHub with a commit number, it stays at this commit until you change it in your workflow file. With `@main`, the new version comes at once.

## 0.2.0

Public since 29 December 2026.

**In short:** there is one new answer, `PIN NOT CHECKED`. Some outputs that were `CAN'T TELL` get it now. The rules for `CHECKED`, `CHECKED?`, `PARTLY CHECKED` and `NOT CHECKED` are the same as before.

### The new answer `PIN NOT CHECKED`

**What it means:** your tests still passed while this output was wrong on its pin, that is where your tests and other modules see it. Only when the design itself used the wrong value too, a test failed, or the simulation did not end. This can happen if your design also reads the output inside, for example a counter that is an output.

**What to do:** let a test read this pin and compare it with the right value, in every step. For an output `count`, this line in the test bench is enough, if `expected` has the right value:

```verilog
if (count !== expected) $fatal(1, "count is wrong");
```

Take the right value from the description of the design, and not from the design file. If you copy it from there, the test also accepts the mistakes of the design.

**When you can leave it:** if no break of this output has `passed`, and the design checks this signal itself (for example with an `assert` in the design file) or nobody uses this pin.

**What 0.1 said:** `CAN'T TELL`, with the reason "noticed only when the design itself also saw the wrong value".

In the table, such a break is now `pin missed` and not `can't tell`. If the tests noticed another break of the same output on its pin, the answer is not `PIN NOT CHECKED`: a test does look at this pin. It stays `CAN'T TELL`, or `PARTLY CHECKED` if a break has `passed`.

It costs a few more runs of your tests: each `pin missed` runs up to two more times, alone. And if there is one, the unchanged design always runs once more at the end.

**If your tests use chance, `PIN NOT CHECKED` can be wrong,** where 0.1 said `CAN'T TELL`. This happens if a test looks at the pin only sometimes, and not in the runs that bugcheck made. There are two kinds of chance:

- **Random values from a seed.** Some tests look at a pin only with some seeds. So bugcheck gives your tests another seed the third time that it runs such a break. If they do not pass there, the answer stays `CAN'T TELL`, and the reason names the seed. This finds many of these tests, but not all.
- **Real chance without a seed,** for example from the time of day. Here each run is different, and another seed does not help. The more rarely a test looks at a pin, the more often this answer is wrong.

**What to do then:** run bugcheck more than once, each time with another `--seed`, and look at the test before you believe the answer. If the answers are different, a test probably looks at this pin sometimes. If they are the same, that is still no proof.

### The new line "Never 1 in these tests"

It stands below the table on the screen and on GitHub, and at the top of the report. It names outputs that are `CHECKED` or `CHECKED?` but never had the value 1 in your tests. For example, for a buffer that is never full:

```text
Never 1 in these tests (for a bus: not one of its bits): full, overflow. The tests pass all the same, so they do not check that these outputs can ever be 1. If they can be 1, let a test make it happen.
```

The same line exists for 0. It is only a hint: the answer and the exit code do not change.

### The exit code

An exit code 0 stays 0. The check on GitHub does not use the exit code: it stays green as before.

`PIN NOT CHECKED` gives 2, as `CAN'T TELL` did. If any break has `passed`, the exit code is 1, also as before. So the same project with the same command almost always gives the same exit code. We know two rare cases in which it changes:

- **From 2 to 1.** The time ran out with the deliberate error in your file, and later your tests missed a break. Then bugcheck gives an answer only if it has seen a test fail with another break. In 0.1, that test had to fail with only the pin wrong. Now it also counts if it fails with the wrong value inside the design. So you can get a table, and the exit code 1, where 0.1 gave no answer.
- **From 1 to 2.** The extra runs can end without an answer: if your tests fail on the unchanged design at the end, for example because they sometimes fail by chance, or if the time that you gave with `--minutes` is over.

**The table can also be missing while the exit code stays 2,** for the same reasons as in the second case. On GitHub the limit is 20 minutes if you did not write another one. It is also missing if three things come together: the time ran out with the deliberate error, no break is `failed`, and with the wrong value inside the design the simulation only did not end.

`python -m bugcheck.record` and `python -m bugcheck.plant` now end with 4, and not with 2, if the module name is wrong, if the file has several modules and you gave no name, or if a link leads your tests out of the project. `bugcheck` itself already did that.

### Old and new results

- **The rules now have the number 4.** In 0.1 it was 3. The number stands in the result file and at the end of the report.
- **Old result files still open,** and they keep their old answers and words.
- **If you compare an old result with a new one:** a change from `CAN'T TELL` to `PIN NOT CHECKED` can come from the new rules alone, also if your tests did not change. To see what a change in your tests did, run the old and the new tests with the same version of bugcheck.
- `bugcheck-report` puts several files on one page only if they come from the same version of bugcheck. The `bugcheck-report` of 0.1 cannot open a file from 0.2.
- **If a script of yours reads the result file:** the words `pin missed` and `PIN NOT CHECKED` are new, and `reason` can now name several reasons, each with its breaks.

### Repaired

At the end, bugcheck removes its temporary folder. In 0.1, this folder could stay on your disk if a program of your tests wrote one more file at this moment. Now bugcheck tries again for a short time.

### Clearer texts

Many sentences on the screen, in the report and in the GitHub text are new, because it was easy to read the old ones wrongly. For example, "They fail, so they use it" is now "They fail, as they should: so they use this file".

## 0.1.0

The first public version, 28 December 2026.
