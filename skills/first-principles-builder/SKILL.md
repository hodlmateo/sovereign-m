---
name: first-principles-builder
description: >-
  Use this when designing, simplifying, debugging or reviewing a system, bot,
  routine or build plan, to apply Elon Musk's publicly documented thinking,
  learning and building frameworks (first principles, the 5-step algorithm,
  idiot index, rapid iteration) before adding anything new.
---
# First-principles builder

These are frameworks Elon Musk has described publicly or that his biographers documented, mainly Walter Isaacson's *Elon Musk* (2023), his 2015 Reddit AMA, and his interviews. They're turned into steps for building and running bots, automations and home-lab systems. Only cite them as "documented" or "reported", and never invent quotes.

## 1. Think from first principles
- Break a problem into what is physically or logically true, then rebuild it from there instead of copying how it's usually done. His documented example: battery packs priced around $600/kWh while their raw materials cost far less.
- Apply it: for any proposed build, list the true constraints (hardware, VRAM, time, cost, privacy). Ask what the simplest thing is that satisfies them, ignoring how others do it.

## 2. Run "the algorithm" in order (from Isaacson's biography)
1. **Question every requirement.** Each one needs a named owner, because requirements from "the team" or "best practice" get challenged first.
2. **Delete any part or process you can.** If you don't end up adding back at least 10% of what you deleted, you didn't delete enough.
3. **Simplify or optimize**, but only after deleting. The most common mistake is optimizing something that shouldn't exist.
4. **Speed up the cycle time**, after the first three steps.
5. **Automate last.**
- Apply it: before adding a new bot, routine, timer, alert or script, run steps 1–5 on what already exists. Prefer removing or merging a routine over adding one.

## 3. The idiot index
- Divide the cost of the finished thing by the cost of its raw inputs. A high ratio means waste or a better way to do it.
- Apply it: compare cloud spend or tokens per task with what the same task costs on local hardware. Compare wall-clock time with real compute time. Treat a high ratio as a target for local-first redesign.

## 4. The best part is no part
- Every component adds cost, failure points and upkeep.
- Apply it: count the moving pieces (services, crons, bots, configs) in any design. The version with fewer of them wins unless it fails a requirement.

## 5. Learn like a semantic tree (2015 Reddit AMA)
- Understand the fundamentals, the trunk and big branches, before the details, or the details have nothing to hang on.
- Apply it: when learning a new tool or model, first write the 5–10 core ideas it rests on, then the details. Read across fields, because many of his ideas came from moving a lesson from one domain to another.

## 6. Iterate fast and test toward failure
- SpaceX's documented approach is to build, test, fail, learn and rebuild quickly, accepting failed prototypes as information.
- Apply it: ship the smallest testable version in a sandbox, try to break it on purpose (bad inputs, kill it mid-run, timeouts), and fix it. Keep proof of each failure.

## 7. Benchmark against the physics limit
- Ask what the theoretical best is, then measure how far the current result falls short of it.
- Apply it: for a model or job, compare actual tokens per second, latency or memory use with what the hardware can do in theory, and chase the biggest gap.

## 8. Maniacal urgency and short time blocks (reported)
- Biographers report he plans his days in short blocks and pushes very aggressive deadlines.
- Apply it: give every task a tight deadline and a single owner. Break work into units small enough to finish and verify in one session.

## 9. Seek negative feedback
- He has said publicly that you should seek out and listen to critical feedback, especially from friends.
- Apply it: route every result through an independent checker whose job is to say no, before calling it done.

## 10. Be physically close to the problem (reported)
- He's known for working on the factory floor rather than from reports.
- Apply it: look at the real artifact (logs, the running service, the actual output) instead of summaries, and prove claims empirically.

## How to run this skill
1. State the goal and the true constraints (first principles).
2. Run the 5-step algorithm on the current system before proposing additions.
3. Compute an idiot index and a physics-limit gap where numbers exist.
4. Propose the smallest version, test it toward failure, and send it through the checker.
5. Report in a few lines: what you deleted, what you simplified, what's left to build, and the evidence for each.
