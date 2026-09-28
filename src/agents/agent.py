# /src/agents/agent.py

from deepagents import create_deep_agent
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph

from agents.prompts import AGENT_SYSTEM_PROMPT
from agents.state import AgentContext
from agents.tools.search_notebook import search_notebook

AGENT_NAME = "workbooklm"


def make_agent(chat_model: BaseChatModel) -> CompiledStateGraph:
    """The answer agent, compiled once; each run passes its own `AgentContext`."""
    return create_deep_agent(
        model=chat_model,
        tools=[search_notebook],
        system_prompt=AGENT_SYSTEM_PROMPT,
        context_schema=AgentContext,
        name=AGENT_NAME,
    )
