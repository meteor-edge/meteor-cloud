import { marked, type Token, type Tokens } from "marked";
import { Fragment, useMemo, type ReactNode } from "react";
import { Link } from "react-router-dom";

const REPO = "https://github.com/meteor-edge/meteor-cloud/";

/**
 * The model's Markdown as React elements. A model can be talked into writing anything by a
 * device name it read, so HTML is shown as text, images are never loaded (their address could
 * carry data away), and only links into this console and its docs can be clicked.
 */
export function Markdown({ text }: { text: string }) {
  const tokens = useMemo(() => marked.lexer(text, { gfm: true, breaks: true }), [text]);
  return <div className="docs-prose min-w-0 break-words text-sm leading-6">{render(tokens)}</div>;
}

function render(tokens: Token[] | undefined): ReactNode {
  return tokens?.map((token, index) => <Fragment key={index}>{element(token)}</Fragment>);
}

function element(token: Token): ReactNode {
  switch (token.type) {
    case "space":
    case "def":
      return null;
    case "paragraph":
      return <p>{render(token.tokens)}</p>;
    case "heading":
      return (
        <p>
          <strong>{render(token.tokens)}</strong>
        </p>
      );
    case "strong":
      return <strong>{render(token.tokens)}</strong>;
    case "em":
      return <em>{render(token.tokens)}</em>;
    case "del":
      return <del>{render(token.tokens)}</del>;
    case "codespan":
      return <code>{token.text}</code>;
    case "code":
      return (
        <pre className="overflow-x-auto">
          <code>{token.text}</code>
        </pre>
      );
    case "br":
      return <br />;
    case "hr":
      return <hr />;
    case "blockquote":
      return <blockquote>{render(token.tokens)}</blockquote>;
    case "list": {
      const list = token as Tokens.List;
      const items = list.items.map((item, index) => <li key={index}>{render(item.tokens)}</li>);
      return list.ordered ? <ol start={list.start || 1}>{items}</ol> : <ul>{items}</ul>;
    }
    case "table": {
      const table = token as Tokens.Table;
      return (
        <div className="overflow-x-auto">
          <table>
            <thead>
              <tr>
                {table.header.map((cell, index) => (
                  <th key={index}>{render(cell.tokens)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {table.rows.map((row, index) => (
                <tr key={index}>
                  {row.map((cell, column) => (
                    <td key={column}>{render(cell.tokens)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    }
    case "link":
      return <AnswerLink link={token as Tokens.Link} />;
    case "image":
      return token.text;
    case "escape":
      return token.text;
    case "text":
      return token.tokens ? render(token.tokens) : decode((token as Tokens.Text).text);
    default:
      return token.raw;
  }
}

function AnswerLink({ link }: { link: Tokens.Link }) {
  const label = render(link.tokens);
  if (/^\/organizations(\/|$)/.test(link.href)) return <Link to={link.href}>{label}</Link>;
  // The docs are a page of their own: a new tab keeps this conversation open.
  if (link.href.startsWith("/docs/") || link.href.startsWith(REPO)) {
    return (
      <a href={link.href} target="_blank" rel="noreferrer">
        {label}
      </a>
    );
  }
  return (
    <>
      {label}
      {link.text !== link.href && ` (${link.href})`}
    </>
  );
}

/** Entities that models write in plain text, such as &amp; React escapes the result again. */
function decode(text: string): string {
  const entities: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" };
  return text.replace(/&(amp|lt|gt|quot|#39);/g, (_, name: string) => entities[name]);
}
