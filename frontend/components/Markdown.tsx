"use client";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Renders assistant message text as markdown.
 *
 * The model routinely replies with bold labels, bullets, and numbered lists —
 * rendering that as raw text left literal `**` and `-` characters on screen.
 *
 * Safety: react-markdown does NOT evaluate raw HTML by default (no
 * `rehype-raw` plugin here), so markup embedded in model output — which may in
 * turn be echoing untrusted product descriptions from a merchant's catalog —
 * cannot inject elements or scripts. That matters directly here: prompt.md §32
 * treats catalog text as untrusted, and this component is where such text
 * reaches the DOM.
 *
 * Styling is explicit per element rather than via a typography plugin, so the
 * result matches the dashboard's existing type scale and stays tight inside a
 * chat bubble (no oversized headings, no runaway margins).
 */
export function Markdown({ children }: { children: string }) {
  return (
    <div className="space-y-2 text-sm leading-relaxed">
      <ReactMarkdown
        // react-markdown ships base CommonMark only. Tables, strikethrough
        // and autolinks are GitHub-Flavored Markdown extensions that need
        // this plugin -- without it the table/th/td handlers below could
        // never fire, so a model replying with a table (exactly what a
        // "list my loyal customers" answer looks like) rendered as raw pipe
        // characters instead.
        remarkPlugins={[remarkGfm]}
        components={{
          p: ({ children }) => <p className="[&:not(:first-child)]:mt-2">{children}</p>,
          strong: ({ children }) => (
            <strong className="font-semibold text-zinc-900 dark:text-zinc-100">{children}</strong>
          ),
          em: ({ children }) => <em className="italic">{children}</em>,
          ul: ({ children }) => (
            <ul className="ml-1 list-inside list-disc space-y-1 [&:not(:first-child)]:mt-2">
              {children}
            </ul>
          ),
          ol: ({ children }) => (
            <ol className="ml-1 list-inside list-decimal space-y-1 [&:not(:first-child)]:mt-2">
              {children}
            </ol>
          ),
          li: ({ children }) => <li className="pl-0.5">{children}</li>,
          // Headings are downscaled: a model emitting `#` inside a chat bubble
          // should not produce page-title-sized text.
          h1: ({ children }) => (
            <p className="text-sm font-semibold text-zinc-900 [&:not(:first-child)]:mt-3 dark:text-zinc-100">
              {children}
            </p>
          ),
          h2: ({ children }) => (
            <p className="text-sm font-semibold text-zinc-900 [&:not(:first-child)]:mt-3 dark:text-zinc-100">
              {children}
            </p>
          ),
          h3: ({ children }) => (
            <p className="text-sm font-semibold text-zinc-900 [&:not(:first-child)]:mt-3 dark:text-zinc-100">
              {children}
            </p>
          ),
          code: ({ children }) => (
            <code className="rounded bg-zinc-100 px-1 py-0.5 font-mono text-[0.85em] text-zinc-800 dark:bg-zinc-800 dark:text-zinc-200">
              {children}
            </code>
          ),
          pre: ({ children }) => (
            <pre className="overflow-x-auto rounded-md bg-zinc-100 p-2.5 font-mono text-[11px] leading-relaxed dark:bg-zinc-950">
              {children}
            </pre>
          ),
          a: ({ href, children }) => (
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className="font-medium text-blue-600 underline decoration-blue-300 underline-offset-2 hover:decoration-blue-500 dark:text-blue-400"
            >
              {children}
            </a>
          ),
          blockquote: ({ children }) => (
            <blockquote className="border-l-2 border-zinc-300 pl-3 text-zinc-600 dark:border-zinc-700 dark:text-zinc-400">
              {children}
            </blockquote>
          ),
          hr: () => <hr className="border-zinc-200 dark:border-zinc-800" />,
          table: ({ children }) => (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">{children}</table>
            </div>
          ),
          th: ({ children }) => (
            <th className="border-b border-zinc-200 px-2 py-1 font-medium text-zinc-500 dark:border-zinc-800">
              {children}
            </th>
          ),
          td: ({ children }) => (
            <td className="border-b border-zinc-100 px-2 py-1 dark:border-zinc-900">{children}</td>
          ),
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}
