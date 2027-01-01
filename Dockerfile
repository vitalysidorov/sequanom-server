ARG MAVEN_IMAGE=mirror.gcr.io/library/maven:3.9-eclipse-temurin-21@sha256:99e61abcff91a9b1333463bd8451fb18495d6eba9250ac66a338b518f8278320
FROM ${MAVEN_IMAGE} AS java-builder
ARG MAVEN_ARGS="-B -ntp"
WORKDIR /build/sequanom/backend
COPY backend/pom.xml .
COPY backend/src ./src
COPY client/web ../client/web
RUN mvn $MAVEN_ARGS clean package -DskipTests

FROM mirror.gcr.io/library/eclipse-temurin:21-jre-noble@sha256:24993b031606539deb2743c4623a63285995177fcabbf8f99378a241dddab5f7
WORKDIR /app
COPY --from=java-builder /build/sequanom/backend/target/*.jar app.jar
EXPOSE 8080
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/* && groupadd -g 10001 exec && useradd --no-log-init -u 10001 -g 10001 -M -s /usr/sbin/nologin user
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD wget -qO- http://127.0.0.1:${MANAGEMENT_SERVER_PORT:-8080}/actuator/health | grep -q UP || exit 1
ENTRYPOINT ["java", "-jar", "app.jar"]