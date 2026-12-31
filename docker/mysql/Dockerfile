ARG DOCKER_IMAGE=mariadb:10.11
FROM $DOCKER_IMAGE

ENV TERM xterm
ENV DEBIAN_FRONTEND noninteractive

RUN apt-get update && \
    # Next step is related to the *eMudhra CA* problem
    # (see: https://emudhra.we-have-a-problem.com/):
    # * let us explicitly install the `ca-certificates`
    #   package, ensuring it is in a secure version
    apt-get install -y ca-certificates && \
    apt-get upgrade -y && \
    apt-get install -y mariadb-plugin-rocksdb && \
    # * just in case, ensure no insecure certificates
    sed -i \
        -e 's|^mozilla/emSign_ECC_Root_CA_-_G3.crt|!&|' \
        -e 's|^mozilla/Comodo_AAA_Services_root.crt|!&|' \
        /etc/ca-certificates.conf && update-ca-certificates && \
    apt-get clean && \
    rm -rf /var/cache/apt/lists/*

RUN ["/bin/bash", "-c", "rm -rf /etc/mysql/conf.d/*"]
COPY ./etc/mysql/conf.d/mariadb.cnf /etc/mysql/conf.d/mariadb.cnf
RUN ["/bin/chmod", "a-w", "/etc/mysql/conf.d"]
RUN ["/bin/chmod", "a-w", "/etc/mysql/conf.d/mariadb.cnf"]
COPY ./etc/mysql/initdb /docker-entrypoint-initdb.d 


HEALTHCHECK --interval=10s --timeout=5s --start-period=120s --retries=5 \
CMD mysqladmin -u $MYSQL_USERNAME -p$MYSQL_ROOT_PASSWORD ping && \
    echo 'show databases' | mysql n6 -h mysql -u $MYSQL_USERNAME -p$MYSQL_ROOT_PASSWORD | grep n6 || exit 1
