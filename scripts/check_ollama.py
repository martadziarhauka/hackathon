import ollama

r = ollama.chat(model="qwen2.5:7b",
                messages=[{"role": "user", "content": "Powiedz cześć po polsku"}])
print(r["message"]["content"])