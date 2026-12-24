import { CloseOutlined, CommentOutlined, SendOutlined, ClearOutlined } from '@ant-design/icons';
import { Button, Input, Spin, Tooltip, Typography } from 'antd';
import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import { streamChat, type ChatMessage } from '../api/chat';
import { getUiConfigs, UI_CONFIG_CHANGED_EVENT } from '../api/sysConfig';

const STORAGE_KEY = 'zoe_ai_assistant_history_v1';
const BALL_POS_KEY = 'zoe_ai_assistant_ball_pos_v1';
const PANEL_POS_KEY = 'zoe_ai_assistant_panel_pos_v1';

interface Pos { x: number; y: number }

function loadPos(key: string): Pos | null {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const p = JSON.parse(raw);
    return p && typeof p.x === 'number' && typeof p.y === 'number' ? p : null;
  } catch {
    return null;
  }
}

function savePos(key: string, p: Pos) {
  try {
    localStorage.setItem(key, JSON.stringify(p));
  } catch {
    /* localStorage 不可用时忽略，不影响拖动本身 */
  }
}

function defaultBallPos(): Pos {
  return { x: 12, y: window.innerHeight - 44 };
}

function defaultPanelPos(): Pos {
  const width = 400;
  const height = Math.max(420, window.innerHeight * 0.72);
  return { x: Math.max(8, window.innerWidth - 24 - width), y: Math.max(8, window.innerHeight - 24 - height) };
}

function clampPos(p: Pos, w: number, h: number): Pos {
  return {
    x: Math.max(0, Math.min(p.x, Math.max(0, window.innerWidth - w))),
    y: Math.max(0, Math.min(p.y, Math.max(0, window.innerHeight - h))),
  };
}

/**
 * 通用拖拽：pointer 事件监听在 window 上，避免 setPointerCapture 影响面板内按钮点击。
 * 位置存 localStorage；justDragged 用于区分「点击悬浮球」与「拖动悬浮球」。
 */
function useDraggable(storageKey: string, defaultPos: () => Pos) {
  const posRef = useRef<Pos>(loadPos(storageKey) ?? defaultPos());
  const [pos, setPos] = useState<Pos>(posRef.current);
  const dragging = useRef<{ sx: number; sy: number; ox: number; oy: number; moved: boolean } | null>(null);
  const sizeRef = useRef(storageKey === BALL_POS_KEY ? { w: 38, h: 38 } : { w: 400, h: Math.max(420, window.innerHeight * 0.72) });
  const [floating, setFloating] = useState(() => Boolean(loadPos(storageKey)));
  const justDragged = useRef(false);

  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      const d = dragging.current;
      if (!d) return;
      const dx = e.clientX - d.sx;
      const dy = e.clientY - d.sy;
      if (!d.moved && Math.abs(dx) < 3 && Math.abs(dy) < 3) return; // 抖动阈值
      d.moved = true;
      setFloating(true);
      const next = clampPos({ x: d.ox + dx, y: d.oy + dy }, sizeRef.current.w, sizeRef.current.h);
      posRef.current = next;
      setPos(next);
    };
    const onUp = () => {
      const d = dragging.current;
      if (!d) return;
      justDragged.current = d.moved;
      if (d.moved) {
        if (storageKey === BALL_POS_KEY && posRef.current.x < 50) {
          setFloating(false);
          try { localStorage.removeItem(storageKey); } catch { /* 仅本次停靠 */ }
        } else savePos(storageKey, posRef.current);
      }
      dragging.current = null;
      document.body.style.userSelect = '';
      // 若拖动后在元素外释放导致 click 不触发，下一帧清除标记。
      window.setTimeout(() => { justDragged.current = false; }, 80);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    return () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      document.body.style.userSelect = '';
    };
  }, [storageKey]);

  // 窗口缩小后把位置拉回可视区。
  useEffect(() => {
    const onResize = () => {
      if (storageKey === PANEL_POS_KEY) sizeRef.current.h = Math.max(420, window.innerHeight * 0.72);
      const next = clampPos(posRef.current, sizeRef.current.w, sizeRef.current.h);
      if (next.x !== posRef.current.x || next.y !== posRef.current.y) {
        posRef.current = next;
        setPos(next);
      }
    };
    onResize();
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [storageKey]);

  const onPointerDown = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    const handle = e.currentTarget as HTMLElement;
    const target = e.target as HTMLElement;
    // 只忽略「把手内部」的按钮/输入框（面板标题栏的清空/关闭按钮）。
    // 悬浮球本身就是一个 button，不能把它当成内部按钮拦掉，否则永远拖不动。
    const interactive = target.closest('button, input, textarea');
    if (interactive && interactive !== handle && handle.contains(interactive)) return;
    // data-drag-size 指向真正需要约束的容器（面板整体，而非仅标题栏）。
    const sizeEl = (handle.closest('[data-drag-size]') as HTMLElement | null) ?? handle;
    const rect = sizeEl.getBoundingClientRect();
    sizeRef.current = storageKey === BALL_POS_KEY ? { w: 38, h: 38 } : { w: rect.width, h: rect.height };
    dragging.current = {
      sx: e.clientX, sy: e.clientY,
      ox: rect.x, oy: rect.y,
      moved: false,
    };
    justDragged.current = false;
    document.body.style.userSelect = 'none';
  }, [storageKey]);

  return { pos, onPointerDown, justDragged, floating };
}

/** 系统级 AI 助手：开关开启后显示；悬浮球与对话面板均可拖动，位置记忆。 */
export function AiAssistant({ compact }: { compact: boolean }) {
  const [enabled, setEnabled] = useState(false);
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>(() => {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed.filter((m) => m?.role && typeof m?.content === 'string') : [];
    } catch {
      return [];
    }
  });
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState('');
  const abortRef = useRef<{ abort: () => void } | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const ballDrag = useDraggable(BALL_POS_KEY, defaultBallPos);
  const panelDrag = useDraggable(PANEL_POS_KEY, defaultPanelPos);

  useEffect(() => {
    getUiConfigs()
      .then((cfg) => setEnabled(Boolean(cfg.ai_assistant_enabled)))
      .catch(() => setEnabled(false));
    const onChanged = (e: Event) => {
      const detail = (e as CustomEvent<{ ai_assistant_enabled?: boolean }>).detail;
      if (detail && typeof detail.ai_assistant_enabled === 'boolean') {
        setEnabled(detail.ai_assistant_enabled);
      } else {
        getUiConfigs().then((cfg) => setEnabled(Boolean(cfg.ai_assistant_enabled))).catch(() => {});
      }
    };
    window.addEventListener(UI_CONFIG_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(UI_CONFIG_CHANGED_EVENT, onChanged);
  }, []);

  useEffect(() => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(messages.slice(-40)));
  }, [messages]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, open]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const send = () => {
    const text = input.trim();
    if (!text || streaming) return;
    setError('');
    const nextMessages: ChatMessage[] = [...messages, { role: 'user', content: text }];
    setMessages([...nextMessages, { role: 'assistant', content: '' }]);
    setInput('');
    setStreaming(true);
    const handle = streamChat(nextMessages, '', {
      onDelta: (delta) => {
        setMessages((prev) => {
          const copy = [...prev];
          const last = copy[copy.length - 1];
          if (last?.role === 'assistant') copy[copy.length - 1] = { ...last, content: last.content + delta };
          return copy;
        });
      },
      onError: (message) => setError(message),
    });
    abortRef.current = handle;
    void handle.done.finally(() => setStreaming(false));
  };

  const clear = () => {
    abortRef.current?.abort();
    setMessages([]);
    setError('');
  };

  // 开关关闭：悬浮球与面板完全不渲染（系统设置页可随时重新开启）。
  if (!enabled) return null;

  return (
    <>
      <Button
        type={ballDrag.floating ? 'primary' : 'text'}
        aria-label="AI 助手"
        title="AI 助手（可拖动，拖至左边缘停靠）"
        icon={<CommentOutlined />}
        onPointerDown={ballDrag.onPointerDown}
        onClick={() => {
          if (ballDrag.justDragged.current) return;
          setOpen(!open);
        }}
        style={ballDrag.floating ? {
          position: 'fixed', left: ballDrag.pos.x, top: ballDrag.pos.y,
          width: 38, height: 38, borderRadius: '50%', color: 'white',
          zIndex: 999, touchAction: 'none', display: open ? 'none' : undefined,
        } : { touchAction: 'none' }}
      >{!compact && !ballDrag.floating && 'AI 助手'}</Button>
      {open && (
        <div
          data-drag-size
          style={{
            position: 'fixed',
            left: panelDrag.pos.x,
            top: panelDrag.pos.y,
            zIndex: 1000,
            width: 400,
            height: '72vh',
            minHeight: 420,
            background: '#fff',
            borderRadius: 12,
            boxShadow: '0 8px 32px rgba(0,0,0,0.2)',
            display: 'flex',
            flexDirection: 'column',
            overflow: 'hidden',
          }}
        >
          <div
            onPointerDown={panelDrag.onPointerDown}
            style={{
              padding: '12px 16px',
              borderBottom: '1px solid #f0f0f0',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              cursor: 'grab',
              touchAction: 'none',
            }}
          >
            <Tooltip title="拖动标题栏可移动面板">
              <Typography.Text strong>AI 助手</Typography.Text>
            </Tooltip>
            <div style={{ display: 'flex', gap: 4 }}>
              <Button type="text" size="small" icon={<ClearOutlined />} onClick={clear} disabled={messages.length === 0}>清空</Button>
              <Button type="text" size="small" aria-label="关闭助手" icon={<CloseOutlined />} onClick={() => setOpen(false)} />
            </div>
          </div>
          <div style={{ flex: 1, overflowY: 'auto', padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
            {messages.length === 0 && (
              <Typography.Paragraph type="secondary" style={{ textAlign: 'center', marginTop: 32 }}>
                询问图谱数据、字典码、依据规则等问题。<br />与抽取使用同一模型（系统设置 → 模型配置）。
              </Typography.Paragraph>
            )}
            {messages.map((m, i) => (
              <div
                key={i}
                style={{
                  alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
                  maxWidth: '86%',
                  padding: '8px 12px',
                  borderRadius: 10,
                  background: m.role === 'user' ? '#e6f4ff' : '#f5f5f5',
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-word',
                  fontSize: 13,
                  lineHeight: 1.6,
                }}
              >
                {m.content || (streaming && i === messages.length - 1 ? <Spin size="small" /> : '')}
              </div>
            ))}
            {error && <Typography.Text type="danger" style={{ fontSize: 12 }}>{error}</Typography.Text>}
            <div ref={bottomRef} />
          </div>
          <div style={{ padding: 12, borderTop: '1px solid #f0f0f0', display: 'flex', gap: 8 }}>
            <Input.TextArea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onPressEnter={(e) => { if (!e.shiftKey) { e.preventDefault(); send(); } }}
              placeholder="输入问题，Enter 发送（Shift+Enter 换行）"
              autoSize={{ minRows: 1, maxRows: 4 }}
              disabled={streaming}
            />
            <Button type="primary" icon={<SendOutlined />} onClick={send} loading={streaming} />
          </div>
        </div>
      )}
    </>
  );
}
