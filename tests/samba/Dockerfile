# A throw-away SMB server for tests/docker_server_recovery.py and the updater's smb_device_round_trip. Never shipped.
# docker build -t lumen-smb-fixture --label org.lumen.gc.disposable=true tests/samba
FROM alpine@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
RUN apk add --no-cache samba-server samba-common-tools && adduser -D -H fixture && mkdir /store
COPY smb.conf /etc/samba/smb.conf
CMD ["sh", "-c", "chown fixture /store; printf '%s\\n%s\\n' \"$SMB_PASSWORD\" \"$SMB_PASSWORD\" | smbpasswd -a -s fixture && exec smbd --foreground --no-process-group --debug-stdout"]
