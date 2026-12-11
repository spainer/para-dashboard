# 0001. Undocumented API routes return the problem+json 404

Date: 2026-12-11
Status: accepted (issue #19, deferring the question raised in the #18 bootstrap review)

## Context

`docs/openapi.yaml` states globally that responses use `Cache-Control: no-store`
and that documented errors are `application/problem+json`, but the `Problem.code`
enum had no value for an unknown route. Unknown `/api/v1` paths (e.g.
`/api/v1/nope`) fell through to Litestar's default handler: plain
`{"status_code":404,"detail":"Not Found"}` JSON with no `Cache-Control` header,
which no client could parse with the contract's problem reader. The V1 spec
(#17) already decided that "unknown API paths return API 404s"; #18 deferred the
error shape to #19, which verifies the REST contract against the OpenAPI doc.

## Decision

Every request the backend cannot route returns a `404`
`application/problem+json` response with `code: route_not_found`,
`Cache-Control: no-store`, and the standard title for the status. The backend
registers a `NotFoundException` handler for this. Because the backend serves
only `/api/v1` routes, every 404 it produces is an API 404; the bundled image
(#29) adds SPA fallback routing, which matches before this handler, so only
truly unknown paths reach it. Unexpected non-HTTP failures likewise return the
documented `500` `internal_error` problem, never exception text.
`MethodNotAllowed` (405) keeps the framework default: `Problem.status`
deliberately does not include 405, and 405 is not a documented response.

## Consequences

- `docs/openapi.yaml` gains the `route_not_found` code and a `RouteNotFound`
  response component documenting the catch-all shape.
- Clients can parse every dashboard error — within documented routes and for
  undocumented `/api` paths alike — with one problem+json reader.
- The browser smoke check now asserts the problem shape for unknown API paths
  instead of the framework's plain JSON.
