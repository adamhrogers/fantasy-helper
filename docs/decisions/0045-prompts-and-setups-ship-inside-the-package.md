# ADR 0045: Prompts and setups ship inside the package

**Status:** Accepted · 2026-11-30 · builds on ADR 0038 (one gateway), 0043 and 0044 (the A3 writer); changes the `evals/setups/*.yaml` plan in `docs/architecture.md`

## Decision

Every prompt the brain sends, and every setup that names them, lives in `src/fantasy_helper/brain/prompts/` and ships in the wheel and the Docker image.

- **Prompts are template files.** Each prompt is a `.txt` file using `string.Template` (`$name` placeholders). Python builds the values (the briefing, the candidate ids, the length limits) and never the wording.
- **`manifest.toml` versions them.** It lists every version of every prompt, oldest first, with the sha256 of the file's bytes and why it changed. The latest entry must match the file. Otherwise loading the catalog fails, and so do the tests and CI, with a message that gives the entry to add: the next version number and the new hash. Earlier entries are never edited or removed, because logged runs and recorded replies name them. `.gitattributes` keeps git from rewriting line endings in these files, so the hash is the same on every machine.
- **A prompt is named `<name>-<version>`**, for example `writer-draft-2`. That name goes on the trace's `prompt` tag and on `fh brain` output, and it will go on the AI's registry rows in A6.
- **A setup names roles and prompts, never models.** `setups/<name>.toml` maps each role's steps to prompts. `baseline` is the writer (`draft`, `rewrite`). `brain-check` is A1's plumbing check. A role's model and effort come from config (`config.settings.role_model`). Today every role reads `FH_BRAIN_MODEL` and `FH_BRAIN_EFFORT` (Sonnet 5.6 at medium; 5.5 until 2026-12-24). A role that needs its own model gets its own setting. So each setting lives in exactly one place.
- **Only a manifest prompt can be sent.** `prompts.render(setup, role, step, **values)` is the only way to make a `RenderedPrompt`. It refuses an unknown setup, role or step, and any missing or extra value. A `BrainRequest` takes nothing else. The trace's `setup` and `prompt` tags come from it.
- **Stable instructions first, the sheet last.** The rules are the same for every sheet and come first. Then come the report kind and the valid ids, then the briefing. A rewrite adds only its list of problems after that, so a draft and its rewrite share everything up to the end of the sheet. Prompt caching stays off for now: the shared instructions are only about 500 tokens, so it would save little.
- **`fh brain setup` is free.** It prints each setup, each role's model and effort, and each prompt's version and short hash.

## Why

- The cloud jobs run from the Docker image, which copies only `src`. Prompts in a top-level `evals/setups/` folder would not be in it. Evals can read the packaged copies.
- A hash makes a silent change impossible. A prompt can't change without a version, so a trace, a logged attempt or a recorded reply always names the exact text that was sent.
- Plain text files keep the wording reviewable in a diff. Template values keep the code responsible for every number (ADR 0004).
- Keeping models out of setups means switching a model or effort is a config change, with no new prompt version.

## Rejected

- **`evals/setups/*.yaml` at the top level** (the earlier plan in `docs/architecture.md`). It is missing from the Docker image, and loading it would need a path outside the package.
- **Prompts as Python string constants** (as in A1 to A3). Their wording is mixed with code, and nothing stops an edit without a new version.
- **Models in each setup.** The same model and effort would then live in two places (the setup and `.env`), and changing one would mean a new setup.
- **Jinja or another template engine.** Prompts need only placeholders, and `string.Template` is in the standard library.
- **A hash of the rendered prompt.** It changes with every sheet, so it can't tell a changed prompt from a changed sheet.

## Consequences

- Changing a prompt is a two-step edit: change the file, then add the manifest entry that the failing test prints. A version that is still unmerged can have its hash updated in place instead.
- Version 1 of `writer-draft` and `writer-rewrite` is A3's text. Its files are not kept, only its hashes. The A2 recorded reply (`tests/fixtures/recorded/brain/baseline_draft.json`) answers `writer-draft-1`.
- Evals (M5) choose a setup by name, and the setup name goes with every result.
