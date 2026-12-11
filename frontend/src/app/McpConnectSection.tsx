import { useState } from 'react'
import { Check, Copy } from 'lucide-react'
import { Button } from '@/components/ui'

const TOKEN_PLACEHOLDER = 'sdl_…'

interface McpClient {
  id: string
  name: string
  /** Куда вставлять фрагмент */
  where: string
  snippet: (url: string, token: string) => string
}

const clients: McpClient[] = [
  {
    id: 'codex',
    name: 'Codex',
    where: 'Файл ~/.codex/config.toml. Токен положите в переменную окружения SDELKA_TOKEN.',
    snippet: (url) => `[mcp_servers.sdelka]\nurl = "${url}"\nbearer_token_env_var = "SDELKA_TOKEN"`,
  },
  {
    id: 'claude-code',
    name: 'Claude Code',
    where: 'Команда в терминале.',
    snippet: (url, token) =>
      `claude mcp add --transport http sdelka ${url} --header "Authorization: Bearer ${token}"`,
  },
  {
    id: 'hermes',
    name: 'Hermes',
    where: 'Файл ~/.hermes/config.yaml.',
    snippet: (url, token) =>
      `mcp_servers:\n  sdelka:\n    url: "${url}"\n    headers:\n      Authorization: "Bearer ${token}"`,
  },
]

/** Готовые настройки MCP для AI-агентов. Свежий токен подставляется, пока он виден на странице */
export function McpConnectSection({ token }: { token?: string }) {
  const [clientId, setClientId] = useState(clients[0].id)
  const [copied, setCopied] = useState<string | null>(null)
  const client = clients.find((item) => item.id === clientId) ?? clients[0]
  const url = `${window.location.origin}/mcp`
  const snippet = client.snippet(url, token ?? TOKEN_PLACEHOLDER)

  async function copy() {
    try {
      await navigator.clipboard.writeText(snippet)
      setCopied(snippet)
    } catch {
      // Буфер недоступен — фрагмент остаётся на экране, его можно выделить
    }
  }

  return (
    <div className="mt-4 border-t border-stone-200 pt-4 dark:border-stone-800">
      <h3 className="text-sm font-semibold text-stone-900 dark:text-stone-100">Подключить AI-агента</h3>
      <p className="mt-1 text-sm text-stone-500 dark:text-stone-400">
        Агент подключается по MCP к адресу{' '}
        <code className="rounded bg-stone-100 px-1 py-0.5 text-xs dark:bg-stone-800">{url}</code> и работает со сделками,
        контактами и задачами от вашего имени: может создавать, менять и удалять всё, что разрешено вашей роли.{' '}
        {token
          ? 'Свежий токен уже подставлен в настройки ниже.'
          : `Выпустите токен и замените им ${TOKEN_PLACEHOLDER} в настройках.`}
      </p>

      <div className="mt-3 flex gap-1" role="tablist" aria-label="AI-агент">
        {clients.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={item.id === client.id}
            onClick={() => setClientId(item.id)}
            className={`rounded-md px-2.5 py-1 text-sm font-medium ${
              item.id === client.id
                ? 'bg-stone-900 text-white dark:bg-stone-100 dark:text-stone-900'
                : 'text-stone-600 hover:bg-stone-100 dark:text-stone-400 dark:hover:bg-stone-800'
            }`}
          >
            {item.name}
          </button>
        ))}
      </div>

      <p className="mt-2 text-xs text-stone-500 dark:text-stone-400">{client.where}</p>
      <div className="mt-2 flex items-start gap-2">
        <pre className="min-w-0 flex-1 overflow-x-auto rounded-md bg-stone-100 px-3 py-2 font-mono text-xs text-stone-900 select-all dark:bg-stone-900 dark:text-stone-100">
          {snippet}
        </pre>
        <Button variant="secondary" onClick={copy} className="shrink-0">
          {copied === snippet ? <Check className="size-4" aria-hidden="true" /> : <Copy className="size-4" aria-hidden="true" />}
          {copied === snippet ? 'Скопировано' : 'Копировать'}
        </Button>
      </div>
    </div>
  )
}
