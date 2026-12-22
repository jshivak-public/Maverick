import React from "react";
import MaverickMark from "./MaverickMark";

export default class AppErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error("Maverick recovered from a frontend error.", error, info);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <main className="maverick-error-boundary">
        <div className="maverick-error-boundary-card">
          <MaverickMark className="maverick-error-boundary-mark" />
          <h1>Maverick hit a frontend error</h1>
          <p>Your project was not intentionally deleted. Reload the app to restore the last saved snapshot.</p>
          <div className="maverick-error-boundary-actions">
            <button type="button" onClick={() => window.location.reload()}>Reload Maverick</button>
            <button type="button" className="secondary" onClick={() => {
              try {
                window.localStorage.removeItem("maverick.workspaces.v1");
                window.localStorage.removeItem("maverick.activeWorkspace.v1");
              } catch { /* browser storage may be unavailable */ }
              window.location.reload();
            }}>Clear cached workspaces</button>
          </div>
          <details><summary>Technical detail</summary><pre>{String(this.state.error?.message || this.state.error)}</pre></details>
        </div>
      </main>
    );
  }
}
