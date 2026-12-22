import { marked, type Token, type Tokens } from "marked";
import { Fragment, useMemo, type ReactNode } from "react";
import { Link } from "react-router-dom";

const REPO_PATH = "/meteor-edge/meteor-cloud/";

/**
 * The model's Markdown as React elements. A model can be talked into writing anything by a
 * device name it read, so HTML is shown as text, images are never loaded (their address could
 * carry data away), and only links into this console and its docs can be clicked.
 */
export function Markdown({ text }: { text: string }) {
  const content = useMemo(() => {
    try {
      return render(marked.lexer(text, { gfm: true, breaks: true }));
    } catch {
      // Thousands of nested ">" or "-" (a model that got stuck) are too deep for the parser.
      return <p className="whitespace-pre-wrap">{text}</p>;
    }
  }, [text]);
  return <div className="docs-prose min-w-0 break-words text-sm leading-6">{content}</div>;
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
  const url = parse(link.href);
  const internal = url?.origin === window.location.origin;
  if (url && internal && /^\/organizations(\/|$)/.test(url.pathname)) {
    return <Link to={url.pathname + url.search + url.hash}>{label}</Link>;
  }
  // The docs are a page of their own: a new tab keeps this conversation open.
  if (
    url &&
    ((internal && url.pathname.startsWith("/docs/")) ||
      (url.origin === "https://github.com" && url.pathname.startsWith(REPO_PATH)))
  ) {
    return (
      <a href={url.href} target="_blank" rel="noreferrer">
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

/** Parsed, so that "/docs/../x" is checked as the browser would open it. */
function parse(href: string): URL | null {
  try {
    return new URL(href, window.location.origin);
  } catch {
    return null;
  }
}

/** Entities that models write in plain text, such as &amp; React escapes the result again. */
function decode(text: string): string {
  const entities: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" };
  return text.replace(/&(amp|lt|gt|quot|#39);/g, (_, name: string) => entities[name]);
}
