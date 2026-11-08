"""A turn-scoped model capability: provider credentials stay in the trusted API."""

# Defaults live in vercel/ai packages/<name>/src/<name>-provider.ts.
SDK_BASE_URLS = {
    '@ai-sdk/openai': 'https://api.openai.com/v1',
    '@ai-sdk/anthropic': 'https://api.anthropic.com/v1',
    '@ai-sdk/google': 'https://generativelanguage.googleapis.com/v1beta',
    '@ai-sdk/mistral': 'https://api.mistral.ai/v1',
    '@ai-sdk/groq': 'https://api.groq.com/openai/v1',
    '@ai-sdk/xai': 'https://api.x.ai/v1',
    '@ai-sdk/togetherai': 'https://api.together.xyz/v1',
    '@ai-sdk/cerebras': 'https://api.cerebras.ai/v1',
    '@ai-sdk/deepinfra': 'https://api.deepinfra.com/v1',
    '@ai-sdk/perplexity': 'https://api.perplexity.ai',
    '@ai-sdk/cohere': 'https://api.cohere.com/v2',
}
