//! The provider and the byte relay share one namespace, never the API's or
//! the host's. Only web joins their bridge. Neither container publishes a port.
use super::*;

impl Peer<'_> {
    pub(super) fn network(&self) -> Result<String> {
        if let Some(cluster) = &self.runtime.cluster {
            return Ok(format!("{}-remote-{}", cluster.name, self.provider.id));
        }
        let meta = root_metadata(&self.runtime.root)?;
        Ok(format!(
            "{}-remote-{}",
            meta["name"].as_str().context("Installation fehlt.")?,
            self.provider.id
        ))
    }

    async fn web(&self, net: &str) -> Result<()> {
        let docker = &self.runtime;
        let label = format!("li.lumen.remote={net}");
        let networks = docker
            .docker(&[
                "network",
                "ls",
                "--filter",
                &format!("label={label}"),
                "--format",
                "{{.Name}}",
            ])
            .await?;
        if !networks.lines().any(|name| name == net) {
            docker
                .docker(&["network", "create", "--label", &label, net])
                .await?;
        }
        let web = docker.compose(&["ps", "-q", "web"]).await?;
        let web = web.trim();
        ensure!(!web.is_empty() && !web.contains('\n'), "Webteil fehlt.");
        let members = docker
            .docker(&[
                "network",
                "inspect",
                "--format",
                "{{range $id, $v := .Containers}}{{println $id}}{{end}}",
                net,
            ])
            .await?;
        if !members.lines().any(|id| id == web) {
            docker
                .docker(&["network", "connect", "--alias", "lumen-web", net, web])
                .await?;
        }
        Ok(())
    }

    pub(super) async fn remove(&self, net: &str) -> Result<()> {
        self.remove_container(net, &format!("{net}-web")).await?;
        self.remove_container(net, net).await
    }

    async fn remove_container(&self, net: &str, name: &str) -> Result<()> {
        let ids = self
            .runtime
            .docker(&[
                "ps",
                "-aq",
                "--filter",
                &format!("label=li.lumen.remote={net}"),
                "--filter",
                &format!("name=^/{name}$"),
            ])
            .await?;
        for id in ids.lines() {
            self.runtime.docker(&["rm", "-f", id]).await?;
        }
        Ok(())
    }

    async fn running(&self, net: &str, name: &str, image: &str) -> Result<bool> {
        let ids = self
            .runtime
            .docker(&[
                "ps",
                "-q",
                "--filter",
                &format!("name=^/{name}$"),
                "--filter",
                &format!("label=li.lumen.remote={net}"),
                "--filter",
                &format!("ancestor={image}"),
            ])
            .await?;
        Ok(!ids.trim().is_empty())
    }

    pub(super) async fn docker_stop(&self) -> Result<()> {
        let net = self.network()?;
        self.remove(&net).await?;
        let docker = &self.runtime;
        let owned = docker
            .docker(&[
                "network",
                "ls",
                "--filter",
                &format!("label=li.lumen.remote={net}"),
                "--format",
                "{{.Name}}",
            ])
            .await?;
        if owned.lines().any(|name| name == net) {
            let members = docker
                .docker(&[
                    "network",
                    "inspect",
                    "--format",
                    "{{range $id, $v := .Containers}}{{println $id}}{{end}}",
                    &net,
                ])
                .await?;
            let web = docker.compose(&["ps", "-q", "web"]).await?;
            if members.lines().any(|id| id == web.trim()) {
                docker
                    .docker(&["network", "disconnect", &net, web.trim()])
                    .await?;
            }
            docker.docker(&["network", "rm", &net]).await?;
        }
        Ok(())
    }

    pub(super) async fn docker_fetch(&self) -> Result<()> {
        if !self.runtime.has_image(self.provider.image).await {
            self.runtime.pull(self.provider.image).await?;
        }
        Ok(())
    }

    pub(super) async fn docker_healthy(&self, s: &State, address: &str) -> Result<()> {
        let net = self.network()?;
        self.web(&net).await?;
        // A lost container needs reconstruction. A network outage only needs
        // the client to reconnect with its existing identity.
        let own = &self.runtime.itself.as_ref().context("Dienst fehlt.")?.image;
        if !self.running(&net, &net, &s.digest).await?
            || !self.running(&net, &format!("{net}-web"), own).await?
        {
            ensure!(self.connect(s, false).await? == address, "Name geändert.");
            return Ok(());
        }
        ensure!(
            self.name().await? == Url::parse(address)?.host_str().unwrap_or_default(),
            "Name geändert."
        );
        Ok(())
    }

    pub(super) async fn docker_connect(&self, s: &State, enrolling: bool) -> Result<String> {
        let docker = &self.runtime;
        let own = &docker.itself.as_ref().context("Dienst fehlt.")?.image;
        let origin = self.origin()?;
        let web = format!(
            "lumen-web:{}",
            origin.port_or_known_default().context("Port fehlt.")?
        );
        let net = self.network()?;
        let label = format!("li.lumen.remote={net}");
        let p = self.provider;
        self.web(&net).await?;
        // An earlier image is used only while it is still on this machine.
        if s.digest == p.image {
            self.docker_fetch().await?;
        }
        let common = [
            "run",
            "-d",
            "--label",
            &label,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--log-driver",
            "none",
            "--user",
            "10001:10001",
        ];
        let relay_name = format!("{net}-web");
        // A client waiting for DNS can outlive a single attempt. Reuse it on
        // recovery so it has time to reconnect even without a relay yet.
        if enrolling || !self.running(&net, &net, &s.digest).await? {
            self.remove(&net).await?;
            let identity = format!("{}:/var/lib/peer", self.dir.join("identity").display());
            let enroll = format!("{}:/enroll:ro", self.dir.join("enroll").display());
            let mut args = common.to_vec();
            args.extend([
                "--name",
                &net,
                "--network",
                &net,
                "--pull=never",
                "-v",
                &identity,
                "-v",
                &enroll,
                "-e",
                "HOME=/var/lib/peer",
            ]);
            for value in p.env {
                args.extend(["-e", value]);
            }
            args.extend(["--entrypoint", p.daemon[0], &s.digest]);
            args.extend_from_slice(&p.daemon[1..]);
            docker.docker(&args).await?;
        }
        let name = self.authenticate(s, enrolling).await?;
        let mut relay = common.to_vec();
        let mode = format!("container:{net}");
        relay.extend([
            "--name",
            &relay_name,
            "--network",
            &mode,
            "--pull=never",
            "--read-only",
        ]);
        let public = format!("{}:/root.crt:ro", self.dir.join("root.crt").display());
        let (protocol, listen) = if p.publish.is_empty() {
            (
                "pass",
                origin.port_or_known_default().context("Port fehlt.")?,
            )
        } else {
            let ca = docker
                .root
                .join("caddy-data/caddy/pki/authorities/local/root.crt");
            crate::model::replace(&self.dir.join("root.crt"), &fs::read(&ca)?, 0o444)?;
            relay.extend(["-v", &public]);
            ("tls", 8443)
        };
        let port = listen.to_string();
        relay.extend([own, "forward-web", protocol, &web, &name, &port]);
        // The relay that serves stays until its successor can start.
        self.remove_container(&net, &relay_name).await?;
        docker.docker(&relay).await?;
        let mut address = Url::parse(&format!("https://{name}"))?;
        if protocol == "pass" {
            address
                .set_port(Some(listen))
                .map_err(|_| anyhow::anyhow!("Port fehlt."))?;
        }
        Ok(address.origin().ascii_serialization())
    }
}
