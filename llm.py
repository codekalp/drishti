import os
from langchain_openai import ChatOpenAI


def get_llm():
    # ChatOpenAI normally talks to OpenAI, but any OpenAI-compatible API works
    # by pointing base_url at a different host.  We use DeepSeek here.
    # All three values come from .env so switching providers = editing one file.
    return ChatOpenAI(
        model=os.environ["OPENAI_MODEL"],
        api_key=os.environ["OPENAI_API_KEY"],
        base_url=os.environ["OPENAI_BASE_URL"],
        # temperature=0 makes responses deterministic — same question, same answer.
        # Anything above 0 introduces randomness, which is undesirable for diagnostics.
        temperature=0,
    )
