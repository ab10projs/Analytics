from pydantic import BaseModel
from typing import Literal
import os

from dotenv import load_dotenv
from anthropic import Anthropic

load_dotenv()

ANTHROPIC_API_KEY = (
    os.getenv("ANTHROPIC_API_KEY","").strip()
)

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL","claude-sonnet-5-5")
client = Anthropic(api_key=os.environ['ANTHROPIC_API_KEY'])

prompt = "what is the first day of the week ?"

response = client.messages.create(
    model= "claude-sonnet-5-5",
    messages=[{'role':'user','content':prompt}],
    max_tokens=50
)

answer = "\n".join(block.text for block in response.content if block.type =="text")
# answer = (block.text for block in response.content)
print(answer)