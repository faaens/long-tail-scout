# Agent guide

Python 3.11+, standard library only. Run `python -m unittest discover -s tests -t .` before every commit; tests are offline and use fixtures.
Never commit `.env`, keys or `scout.db`. Every screen or message that shows market data carries "Data by Coingecko API".
The LLM may only make a verdict more cautious; keep `llm.merge` and its test.
