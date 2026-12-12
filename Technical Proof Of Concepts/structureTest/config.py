import os
from dotenv import load_dotenv
from anthropic import Anthropic

load_dotenv()


ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL")
MAX_TOKENS = int(os.getenv("MAX_TOKENS"))

client = Anthropic(api_key=ANTHROPIC_API_KEY)