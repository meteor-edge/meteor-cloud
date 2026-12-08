import { useState } from "react";

/** Spin only for this click. Background polling must not disable the button. */
export function useRefreshAction(action: () => Promise<unknown>) {
  const [refreshing, setRefreshing] = useState(false);
  function refresh() {
    setRefreshing(true);
    return Promise.resolve(action()).finally(() => setRefreshing(false));
  }
  return { refreshing, refresh };
}
