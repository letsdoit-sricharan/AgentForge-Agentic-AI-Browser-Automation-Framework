# AgentForge web image (M17): the built React app, served by Caddy, which
# also forwards /api and /health to the API container.
#
# SITE_ADDRESS decides how it is served (see Caddyfile):
#   ":80"                    plain HTTP (local use; browsers allow the
#                            sign-in cookie on http://localhost only)
#   "agentforge.example.com" HTTPS, with a certificate Caddy obtains itself

FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/dist /srv
ENV SITE_ADDRESS=":80" \
    API_UPSTREAM="api:8000"
EXPOSE 80 443
