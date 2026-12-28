import aiofiles

from demetra.settings import BASE_PATH


async def get_prompt(name: str, **kwargs) -> str:
    """
    Load a prompt by name. There are three delivery paths with different brace rules:

    - With kwargs (e.g. merge_agent, rebase_agent, resolve_questions, tests_agent):
      rendered here via Python ``str.format``. Use single ``{placeholder}`` for
      substitution; any literal brace must be escaped as ``{{`` / ``}}``.
    - Without kwargs, as an OpenRouter system prompt (e.g. analyze_ticket,
      extract_questions, summarize_review, generate_pr_description): returned raw
      and handed to a LangChain ``ChatPromptTemplate`` (f-string mode), which fills
      placeholders from the chain inputs. Any literal brace there must also be
      doubled (``{{`` / ``}}``).
    - Without kwargs, as an OpenCode agent task (review_agent, validate_agent):
      returned raw and sent to the agent's stdin unchanged, so a brace is literal
      and a doubled ``{{`` reaches the agent as two braces.
    """
    async with aiofiles.open(BASE_PATH / f"demetra/prompts/{name}.md") as file:
        content = await file.read()
    if kwargs:
        return content.format(**kwargs)
    return content
