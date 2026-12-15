import DOMPurify from 'dompurify'
import katex from 'katex'
import { marked } from 'marked'

marked.setOptions({
  gfm: true,
  breaks: true,
})

function renderTex(tex: string, display: boolean): string {
  return katex.renderToString(tex.trim(), { displayMode: display, throwOnError: false, strict: 'ignore' })
}

/** Pull $...$ / $$...$$ out before Markdown, so formulas stay intact inside code. */
function stashMath(source: string): { text: string; blocks: string[] } {
  const blocks: string[] = []
  const keep = (tex: string, display: boolean) => {
    const token = `⟦MATH${blocks.length}⟧`
    blocks.push(renderTex(tex, display))
    return token
  }
  const text = source
    .split(/((?:```[\s\S]*?```)|(?:`[^`\n]+`))/g)
    .map(part => {
      if (part.startsWith('`')) return part
      return part
        .replace(/\$\$([\s\S]+?)\$\$/g, (_, tex: string) => keep(tex, true))
        .replace(/(^|[^\\$])\$([^\n$]+?)\$(?!\$)/g, (_, lead: string, tex: string) => lead + keep(tex, false))
    })
    .join('')
  return { text, blocks }
}

export function renderMarkdown(source: string): string {
  const { text, blocks } = stashMath(source ?? '')
  const raw = marked.parse(text, { async: false }) as string
  const html = DOMPurify.sanitize(raw, { USE_PROFILES: { html: true } })
  return html.replace(/⟦MATH(\d+)⟧/g, (_, id: string) => blocks[Number(id)] ?? '')
}
