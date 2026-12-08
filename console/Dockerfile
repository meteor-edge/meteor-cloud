# Build context: console
FROM node:22-alpine AS build

WORKDIR /app

# Empty means same-origin API calls (console and API behind one ingress/proxy).
ARG VITE_API_BASE_URL=
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
# Empty means the console's own /docs page (built from the `docs` context below).
ARG VITE_DOCS_BASE_URL=
ENV VITE_DOCS_BASE_URL=${VITE_DOCS_BASE_URL}

COPY package.json package-lock.json* ./
RUN npm ci

COPY . ./
# The repository's docs/ folder, a named build context:
#   docker build --build-context docs=docs console   (compose: additional_contexts)
COPY --from=docs . /docs
RUN npm run build

FROM nginx:1.31-alpine

COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
