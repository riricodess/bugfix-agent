import os
import sys
from dotenv import load_dotenv
from google import genai

load_dotenv()
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
model = sys.argv[1] if len(sys.argv) > 1 else "gemini-helium"
try:
    r = client.models.generate_content(model=model, contents="Say hi in one word.")
    print("OK:", r.text)
except Exception as e:
    print("FULL ERROR:\n", e)