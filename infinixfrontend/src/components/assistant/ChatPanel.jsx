import { useEffect, useRef, useState } from 'react';
import { Bot, Loader2, MessageSquare, Send, X } from 'lucide-react';
import { assistantService } from '../../services/assistantService';
import { getErrorMessage } from '../../utils/errorHandler';
import { ConfirmAction } from './ConfirmAction';

const SUGGESTED_PROMPTS = [
  'Suggest food under ₹50',
  'What can I order right now?',
  'What is the status of my order?',
  'Which pickup options fit my class schedule?',
  'Show available rescue offers',
];

export function ChatPanel() {
  const [isOpen, setIsOpen] = useState(false);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [actionBusyId, setActionBusyId] = useState(null);
  const [error, setError] = useState('');
  const [messages, setMessages] = useState([
    {
      id: 'welcome',
      sender: 'assistant',
      text: 'Hi! Ask me for menu recommendations, order status, or rescue offers. Any action I propose requires your explicit confirmation.',
      pending_action: null,
    },
  ]);

  const endRef = useRef(null);

  useEffect(() => {
    if (isOpen) {
      endRef.current?.scrollIntoView({ behavior: 'smooth' });
    }
  }, [messages, isOpen]);

  const submitPrompt = async (rawText) => {
    const trimmed = String(rawText || '').trim();
    if (!trimmed || sending) return;

    const userMsg = {
      id: `u_${Date.now()}`,
      sender: 'user',
      text: trimmed,
      pending_action: null,
    };
    setMessages((prev) => [...prev, userMsg]);
    setInput('');
    setError('');
    setSending(true);

    try {
      const response = await assistantService.sendMessage(trimmed);
      setMessages((prev) => [
        ...prev,
        {
          id: `a_${Date.now()}`,
          sender: 'assistant',
          text: response.reply,
          pending_action: response.pending_action || null,
        },
      ]);
    } catch (err) {
      setError(getErrorMessage(err, 'Assistant could not respond.'));
    } finally {
      setSending(false);
    }
  };

  const handleSend = (e) => {
    if (e) e.preventDefault();
    submitPrompt(input);
  };

  const handleConfirm = async (actionId) => {
    if (actionBusyId) return;
    setActionBusyId(actionId);
    setError('');
    try {
      const res = await assistantService.confirmAction(actionId);
      setMessages((prev) =>
        prev
          .map((m) =>
            m.pending_action?.id === actionId ? { ...m, pending_action: null } : m
          )
          .concat({
            id: `c_${Date.now()}`,
            sender: 'assistant',
            text: res.reply || 'Action confirmed.',
            pending_action: null,
          })
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Failed to confirm action.'));
    } finally {
      setActionBusyId(null);
    }
  };

  const handleCancel = async (actionId) => {
    if (actionBusyId) return;
    setActionBusyId(actionId);
    setError('');
    try {
      const res = await assistantService.cancelAction(actionId);
      setMessages((prev) =>
        prev
          .map((m) =>
            m.pending_action?.id === actionId ? { ...m, pending_action: null } : m
          )
          .concat({
            id: `x_${Date.now()}`,
            sender: 'assistant',
            text: res.reply || 'Action cancelled.',
            pending_action: null,
          })
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Failed to cancel action.'));
    } finally {
      setActionBusyId(null);
    }
  };

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent?.isComposing) {
      e.preventDefault();
      handleSend();
    }
  };

  return (
    <div className="fixed bottom-20 right-4 z-40 md:bottom-6 md:right-6">
      {isOpen ? (
        <section
          aria-label="SmartCanteen Gemini Assistant"
          className="flex h-[32rem] w-[calc(100vw-2rem)] max-w-sm flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl"
        >
          <div className="flex items-center justify-between bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-3 text-white">
            <div className="flex items-center gap-2">
              <Bot className="h-5 w-5" aria-hidden="true" />
              <div>
                <h2 className="text-sm font-bold">SmartCanteen Assistant</h2>
                <p className="text-[11px] text-indigo-100">Powered by backend Gemini API</p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setIsOpen(false)}
              aria-label="Close assistant panel"
              className="rounded-lg p-1.5 text-indigo-100 hover:bg-white/10 hover:text-white"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>

          {/* Suggested Prompts */}
          <div className="flex gap-1.5 overflow-x-auto border-b border-slate-200 bg-slate-50 px-3 py-2">
            {SUGGESTED_PROMPTS.map((prompt) => (
              <button
                key={prompt}
                type="button"
                disabled={sending}
                onClick={() => submitPrompt(prompt)}
                className="shrink-0 rounded-full border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-700 hover:border-violet-500 hover:text-violet-700 disabled:opacity-50"
              >
                {prompt}
              </button>
            ))}
          </div>

          <div className="flex-1 space-y-3 overflow-y-auto bg-canteen-bg p-4">
            {messages.map((msg) => (
              <div
                key={msg.id}
                className={`flex flex-col ${
                  msg.sender === 'user' ? 'items-end' : 'items-start'
                }`}
              >
                <div
                  className={`max-w-[85%] whitespace-pre-line rounded-2xl px-3.5 py-2.5 text-sm ${
                    msg.sender === 'user'
                      ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white'
                      : 'border border-slate-200 bg-white text-slate-800 shadow-sm'
                  }`}
                >
                  {msg.text}
                </div>
                {msg.pending_action ? (
                  <div className="w-full max-w-[90%]">
                    <ConfirmAction
                      action={msg.pending_action}
                      busy={actionBusyId === msg.pending_action.id}
                      onConfirm={handleConfirm}
                      onCancel={handleCancel}
                    />
                  </div>
                ) : null}
              </div>
            ))}

            {sending ? (
              <div className="flex items-center gap-2 text-xs text-slate-500">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-violet-600" aria-hidden="true" />
                Thinking...
              </div>
            ) : null}

            {error ? (
              <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700">
                {error}
              </p>
            ) : null}
            <div ref={endRef} />
          </div>

          <form
            onSubmit={handleSend}
            className="flex items-center gap-2 border-t border-slate-200 bg-white p-3"
          >
            <label htmlFor="assistant-chat-input" className="visually-hidden">
              Ask SmartCanteen Assistant
            </label>
            <input
              id="assistant-chat-input"
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="Ask about food, slots, or orders..."
              enterKeyHint="send"
              className="flex-1 rounded-xl border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-violet-600 focus:outline-none"
            />
            <button
              type="submit"
              disabled={sending || !input.trim()}
              aria-label="Send message"
              className="inline-flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 text-white hover:opacity-95 disabled:cursor-not-allowed disabled:from-slate-300 disabled:to-slate-300"
            >
              <Send className="h-4 w-4" aria-hidden="true" />
            </button>
          </form>
        </section>
      ) : (
        <button
          type="button"
          onClick={() => setIsOpen(true)}
          aria-expanded={false}
          className="inline-flex min-h-[48px] items-center gap-2 rounded-full bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-3 text-sm font-bold text-white shadow-lg transition-transform hover:scale-[1.03]"
        >
          <MessageSquare className="h-4 w-4" aria-hidden="true" />
          <span>AI Assistant</span>
        </button>
      )}
    </div>
  );
}
