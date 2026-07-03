function json(data, status = 404) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
    },
  });
}

export function onRequest(context) {
  return json({
    error: "Not found.",
    path: new URL(context.request.url).pathname,
    mode: "edgeone-edge",
  });
}
