import { Component, type ReactNode } from "react";

/** The panel is an extra: when it cannot load (after an update) or breaks, the page stays. */
export class PanelBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <p
        role="alert"
        className="fixed bottom-4 right-4 z-40 rounded-md border border-border bg-background px-4 py-3 text-sm shadow-xl"
      >
        Meteora could not be opened. Reload the page to try again.
      </p>
    );
  }
}
