#!/bin/sh

# This is related to the *eMudhra CA* problem
# (see: https://emudhra.we-have-a-problem.com/):
sudo sed -i \
    -e 's|^mozilla/emSign_ECC_Root_CA_-_G3.crt|!&|' \
    -e 's|^mozilla/Comodo_AAA_Services_root.crt|!&|' \
    /etc/ca-certificates.conf >/dev/null 2>&1 || exit 1
sudo update-ca-certificates >/dev/null 2>&1 || exit

sudo /usr/sbin/rsyslogd >/dev/null 2>&1
sudo service rsyslog start >/dev/null 2>&1
. /home/dataman/venv-n6datapipeline/bin/activate
exec "$@"
