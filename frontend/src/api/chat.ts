/** AI 助手对话：SSE 流式消费（fetch + ReadableStream，axios 不支持流）。 */

export interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
}

export interface ChatStreamHandlers {
  onDelta: (text: string) => void;
  onDone?: (model: string) => void;
  onError?: (message: string) => void;
}


/** 发送对话；流式回调逐 token 触发。返回 abort 句柄。 */
export function streamChat(
  messages: ChatMessage[],
  context: string,
  handlers: ChatStreamHandlers,
): { abort: () => void; done: Promise<void> } {
  const controller = new AbortController();
  const done = (async () => {
    try {
      const response = await fetch(`${import.meta.env.VITE_API_BASE_URL || '/api'}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages, context }),
        signal: controller.signal,
      });
      if (!response.ok || !response.body) {
        let detail = `HTTP ${response.status}`;
        try {
          const data = await response.json();
          if (data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string') {
            detail = data.detail;
          }
        } catch { /* keep status text */ }
        handlers.onError?.(detail);
        return;
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      for (;;) {
        const { value, done: finished } = await reader.read();
        if (finished) break;
        buffer += decoder.decode(value, { stream: true });
        // SSE 帧以空行分隔；保留不完整尾巴等下一个 chunk。
        const frames = buffer.split('\n\n');
        buffer = frames.pop() ?? '';
        for (const frame of frames) {
          const line = frame.split('\n').find((l) => l.startsWith('data:'));
          if (!line) continue;
          try {
            const payload = JSON.parse(line.slice(5).trim());
            if (payload && typeof payload === 'object') {
              if (typeof payload.delta === 'string' && payload.delta) handlers.onDelta(payload.delta);
              if (payload.error) { handlers.onError?.(String(payload.error)); return; }
              if (payload.done) { handlers.onDone?.(String(payload.model || '')); return; }
            }
          } catch { /* 跳过半截 JSON */ }
        }
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      handlers.onError?.(err instanceof Error ? err.message : '网络错误');
    }
  })();
  return { abort: () => controller.abort(), done };
}
