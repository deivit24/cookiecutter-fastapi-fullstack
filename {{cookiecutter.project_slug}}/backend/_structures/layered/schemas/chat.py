from pydantic import BaseModel, Field


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    model: str | None = Field(default=None, max_length=255)  # None = the conversation's model
    # Search the conversation's workspace for context. Ignored without a workspace.
    use_kb: bool = True
