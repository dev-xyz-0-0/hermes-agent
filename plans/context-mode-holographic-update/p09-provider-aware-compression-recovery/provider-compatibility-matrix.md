# P0.9 provider coverage

These checks use synthetic credentials and intercepted requests. They verify client selection and request construction, without establishing account access, availability, quota or provider acceptance.

| Route | Summary path | Offline check |
|---|---|---|
| DeepSeek | Provider API key and Chat Completions | Real SDK request to the specified endpoint, 403 to 401 replay, corrected authorization and successful commit |
| OpenAI API | Native API key, text-only Chat Completions | Alias resolution, model and output parameter |
| OpenAI Codex | OAuth Responses adapter | Mocked Responses stream, model normalization and disabled storage |
| xAI OAuth | OAuth via auxiliary Chat Completions | Auto selection, 401/402/403/429/503, credential replacement and suppression |
| xAI API | Provider key via auxiliary Chat Completions | Same endpoint with independent credentials |
| Anthropic | Native Messages adapter | Mocked SDK messages request |
| Google Gemini | Google-compatible endpoint | Alias and paired key |
| OpenRouter | Chat Completions | Vendor-qualified model and paired key |
| Nous | Portal credentials | Mocked account and intercepted chat request |
| Other registered API-key providers | Registry | Parameterized client construction with explicit key |
| Named custom provider | Saved compatible endpoint | Intercepted request using configured credential |
| Custom remote endpoint | Explicit pair | Reject unpaired remote endpoints and isolate unrelated credentials |
| Local compatible endpoint | Local SDK placeholder | Verify local client does not inherit the OpenAI key |

The auxiliary text path can use a different transport from ordinary tool-enabled inference. Model lists are not discovered dynamically. Test every production model and auth account in staging before relying on it for recovery.

Additional tests exercise ordinary agent fallback activation for DeepSeek, OpenAI API, xAI API, xAI OAuth, Codex OAuth and custom endpoints. The tests verify transport choice independently of the summary worker. They also cover an explicit custom name matching a provider alias, missing and replaced credentials, a key supplied through api_key_env, non-text modalities and expiry of the 600-second cooldown.
