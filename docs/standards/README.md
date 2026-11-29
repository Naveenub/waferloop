# Standards excerpts for the spec agent

Put `*.md` / `*.txt` excerpts here (or anywhere) and set `WL_STANDARDS_DIR` to that directory. The spec agent
retrieves the most relevant paragraphs for each requirements text and shows them to the model as data.

Nothing is bundled. Add only text you are allowed to redistribute; most published standards are not.
Paragraphs are separated by blank lines and capped at 800 characters when indexed.

```python
from agents.spec.agent import SpecAgent
from agents.spec.rag import StandardsIndex

agent = SpecAgent(complete, standards=StandardsIndex.from_env())
```
