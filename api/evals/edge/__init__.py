"""Edge-case suites for the hosted Twiggy Genie API.

Suites (python -m evals.edge --suite NAME):
  server  MCP and REST behaviour: auth, protocol, isolation, confirmation, carts, closed cities, search, ETA,
          lifecycle and token expiry. No LLM.
  sweep   exhaustive diet, allergen and injection guardrail sweeps through MCP. No LLM.
  agent   chat scenarios s01..s28 against the Genie. Calls the rate-limited model.
  probes  follow-up probes: multi-turn edits, Hinglish, cancel UX, quantity, vague prompts, chat-stated
          allergens. Calls the rate-limited model.

CLI: python -m evals.edge --suite {server,sweep,agent,probes,all} [--base-url URL] [--only a,b,c] [--rpm N]
[--skip-slow] [--out-dir DIR]. --suite is required, and 'all' runs server, sweep, agent, probes in that order.
"""
