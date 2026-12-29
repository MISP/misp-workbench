// A saved feed's header values read back masked, and sending the mask back
// keeps the stored value. The feed form edits the first header only.

export function authFromHeaders(headers) {
  const [stored] = Object.entries(headers || {});
  return {
    type: stored ? "header" : "none",
    header_name: stored?.[0] ?? "Authorization",
    header_value: stored?.[1] ?? "",
  };
}

/**
 * The headers to save, given the form's auth and the feed's saved headers.
 */
export function headersFromAuth(auth, savedHeaders) {
  if (auth.type !== "header" || !auth.header_name) return {};
  const [stored, ...others] = Object.entries(savedHeaders || {});
  // Emptying the secret is not removing it: that is "No Authentication".
  const value =
    auth.header_value || (auth.header_name === stored?.[0] ? stored[1] : "");
  if (!value) return {};
  return { ...Object.fromEntries(others), [auth.header_name]: value };
}
