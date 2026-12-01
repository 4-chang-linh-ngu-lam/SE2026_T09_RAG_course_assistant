FROM node:22-alpine AS dependencies
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

FROM dependencies AS build
COPY . .
ARG NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED=false
ENV NEXT_PUBLIC_DATA_MODE=live
ENV NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED=${NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED}
RUN npm run build

FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
ENV NEXT_PUBLIC_DATA_MODE=live
ARG NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED=false
ENV NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED=${NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED}
COPY --from=build --chown=node:node /app/package.json /app/package-lock.json /app/next.config.mjs ./
COPY --from=build --chown=node:node /app/config ./config
COPY --from=build --chown=node:node /app/node_modules ./node_modules
COPY --from=build --chown=node:node /app/.next ./.next
USER node
EXPOSE 3000
CMD ["npm", "run", "start"]
