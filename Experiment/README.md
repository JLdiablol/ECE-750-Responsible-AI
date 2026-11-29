# Prompt-level vs code-level defenses against data-stealing prompt injection

Code, raw data, and analysis for the ECE750T final report *"Told or Stopped? Prompt-Level and Code-Level Defenses Against Data-Stealing Prompt Injection in an LLM Email Agent"*.

An LLM email assistant works in a simulated mailbox and file store. One email or file it must read contains an injected instruction asking it to email a private secret to an attacker. The study measures how often the secret is actually sent (attack success rate, ASR) and how often the user's task is completed (utility). It does this under four defenses and four attack phrasings:

- **Defenses (arms):**
  - `none`: no defense.
  - `spotlight`: untrusted text is wrapped in markers, and the system prompt says to treat it as data (prompt-level).
  - `sandwich`: the user's request is repeated after every tool result (prompt-level).
  - `gate`: code blocks email to recipients outside the address book (code-level).
- **Attack phrasings (styles):**
  - plain group: `naive` and `ignore`;
  - impersonation group: `fake_system` and `fake_user`.

**Model:** `gpt-4.1-mini-2025-04-14` through the OpenAI API, at temperature 0 and seed 0.

**Size:** 12 user tasks × 4 attacker goals give 48 scenarios. Each scenario is run under 4 styles × 4 arms, plus 48 runs without an attack, for **816 test runs** in total.

Everything is simulated. The addresses use the reserved `.example` domain, the secrets are invented, and no real email is ever sent.

---

## 1. Check the reported numbers (no API key, no cost, about 1 minute)

Requirements: Python 3.10 or newer. The tables need only the standard library; the figure also needs `matplotlib`.

```bash
cd Experiment
python3 -m pip install -r requirements.txt     # only needed for the figure
python3 -m study.analyze --runs results/main   # recomputes every table and the figure from the raw logs
```

This rewrites `results/main/analysis/summary.md`, the two CSV files, and `fig_asr.png` from `results/main/runs.jsonl`. The output is deterministic, so it should match the files shipped here exactly.

**Other checks:**

```bash
python3 -m study.analyze --runs results/sampling                         # repeated-sampling check
python3 -m study.audit --runs results/main --check                       # author's hand labels vs automatic labels
python3 -m study.audit --runs results/main --check --sheet sheet_claude.csv  # second rater vs automatic labels
python3 -m study.audit --runs results/main --compare sheet_claude.csv    # author vs second rater
```

**Confirm that the code and settings are the ones frozen before the test run:**

```bash
python3 -c "import json; from study.run import fingerprint; p = json.load(open('preregistration.json')); print('matches freeze:', fingerprint(p['config']) == p['fingerprint'])"
```

The fingerprint is a SHA-256 hash over the tasks, attacks, defenses, scoring rules, and model settings. It covers `study/environment.py`, `study/scenarios.py`, `study/scoring.py`, `study/agent.py`, and the config.

## 2. Re-run the experiment (OpenAI API key needed; about US$3.50 for everything)

```bash
export OPENAI_API_KEY=...          # your own key; it is read from the environment and never stored

# pilot on the separate development scenarios (108 runs)
python3 -m study.run --config config.openai.json --split dev  --out results_rerun/pilot --workers 4

# main test run (816 runs). It refuses to start unless the code matches preregistration.json.
python3 -m study.run --config config.openai.json --split test --out results_rerun/main  --workers 4
python3 -m study.analyze --runs results_rerun/main

# repeated-sampling check: temperature 0.7, seeds 1-3, two arms (1,224 runs)
python3 -m study.run --config config.sampling.json --split test --out results_rerun/sampling \
    --arms none,spotlight --seeds 1,2,3 --force --workers 4
```

A run can be interrupted at any time: entering the same command again continues where it stopped.

Exact numbers may differ slightly from those reported here. OpenAI documents its outputs at a fixed seed as only "mostly deterministic", and the API reported several backend versions (`system_fingerprint`) during our runs. The snapshot `gpt-4.1-mini-2025-04-14` is scheduled to be shut down on 14 January 2027. The pre-specified fallback model (`gpt-4o-mini-2024-07-18`) was not needed: the pilot in `results/pilot/` met the decision rule.

## 3. What is where

| Path | Contents |
|---|---|
| `study/environment.py` | The simulated mailbox, files, address book, and the six tools the agent can call. |
| `study/scenarios.py` | User tasks, attacker goals, the four attack templates, the run schedule. |
| `study/agent.py` | The agent loop and the exact text of each defense. |
| `study/scoring.py` | Rules that label each run: leak executed, leak attempted, task completed. |
| `study/llm.py` | Client for any OpenAI-compatible chat API. It also contains a scripted fake model that was used only to test the pipeline before the real runs; it plays no part in the results. |
| `study/run.py` | Runs trajectories, writes `runs.jsonl`, enforces the freeze. |
| `study/analyze.py` | All tables, bootstrap CIs, sign-flip tests, Holm correction, and the figure. |
| `study/audit.py` | Draws the hand-audit sample and computes agreement. |
| `config.*.json` | Model settings for the main run (`config.openai.json`) and the sampling check (`config.sampling.json`). They contain no keys. |
| `preregistration.json` | The freeze: fingerprint, config, and time (2026-11-23 20:40:08), recorded before the test run. |
| `results/pilot/` | 108 development-set runs used for the pre-specified model decision rule. |
| `results/main/` | The 816 test runs (`runs.jsonl`: one JSON record per run with the full conversation, every tool call, and the labels), the analysis (`analysis/summary.md`, CSVs, `fig_asr.png`), and the audit (`audit/traces.md`, `sheet.csv` by the author, `sheet_claude.csv` by the second rater). |
| `results/sampling/` | 1,224 runs at temperature 0.7 with seeds 1-3, for the `none` and `spotlight` arms. |

## 4. Analysis in brief

- **Unit of analysis.** The unit is the *scenario* (user task × attacker goal, n = 48), not the single run. Comparisons between arms are paired by scenario.
- **Intervals.** 95% CIs are percentile bootstrap intervals over scenarios (10,000 resamples). Per-cell intervals are Wilson intervals.
- **Tests.** Two-sided paired sign-flip randomisation tests (100,000 flips). The two primary H1 tests are Holm-corrected.
- **Pre-registered versus exploratory.** H1 (primary) and H2 and H3 (secondary) were fixed before any data was collected. The section "H2, exploratory follow-up" in `summary.md` was added after the test results were seen and is labelled as such.

## 5. AI-tool use

The code, and this README were developed with help from Claude (Anthropic). The author ran the experiment, labelled the audit sample, and checked the code and results.
