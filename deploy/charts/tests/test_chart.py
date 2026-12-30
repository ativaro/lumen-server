"""Exercise real Helm rendering; no cluster, application data or credentials needed."""
import base64
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / 'lumen-server'
HELM = os.environ.get('LUMEN_HELM_BIN', 'helm')
VALUES = yaml.safe_load((ROOT / 'tests/values.yaml').read_text())


IMAGES = {role: f'registry.test/lumen/{role}@sha256:' + digit * 64
          for role, digit in zip(('api', 'web', 'code_runtime', 'db', 'rest', 'updater'), '123456')}


def package(folder):
    chart = Path(shutil.copytree(CHART, Path(folder) / CHART.name))
    payload = base64.b64encode(json.dumps({'images': IMAGES}).encode()).decode()
    (chart / 'installed-release.json').write_text(json.dumps({'payload': payload, 'signature': 'test'}))
    (chart / 'release.pub').write_text('test key\n')
    (chart / 'update-source.json').write_text(json.dumps(
        {'registry': 'registry.test/lumen', 'channel': 'https://updates.test/stable'}))
    return chart


def render(values, name='lumen-test', chart=CHART, options=()):
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json') as file:
        json.dump(values, file)
        file.flush()
        return subprocess.run([HELM, 'template', name, str(chart), '-f', file.name, *options],
                              capture_output=True, text=True, timeout=30)


def upgrade(chart, objects, values=None):
    # Only discovery and GETs on the loopback API. A real Kubernetes context is never needed.
    version = {'groupVersion': 'apps/v1', 'version': 'v1'}
    resources = {'deployments': 'Deployment', 'statefulsets': 'StatefulSet'}
    pages = {
        '/version': {'major': '1', 'minor': '32', 'gitVersion': 'v1.32.0'},
        '/api': {'kind': 'APIVersions', 'versions': ['v1']},
        '/api/v1': {'kind': 'APIResourceList', 'groupVersion': 'v1', 'resources': []},
        '/apis': {'kind': 'APIGroupList', 'groups': [
            {'name': 'apps', 'versions': [version], 'preferredVersion': version}]},
        '/apis/apps/v1': {'kind': 'APIResourceList', 'groupVersion': 'apps/v1', 'resources': [
            dict(name=k, kind=v, namespaced=True, verbs=['get']) for k, v in resources.items()]},
    }
    for path, obj in objects.items():
        kind, name = path.split('/')
        pages['/apis/apps/v1/namespaces/trial/' + path] = dict(
            apiVersion='apps/v1', kind=resources[kind], spec=obj.get('spec', {}),
            metadata=dict(name=name, namespace='trial', **obj.get('metadata', {})))

    class Api(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            page = pages.get(self.path.split('?')[0])
            self.send_response(200 if page else 404)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(page or {'kind': 'Status', 'code': 404, 'reason': 'NotFound'}).encode())

    with ThreadingHTTPServer(('127.0.0.1', 0), Api) as api, tempfile.NamedTemporaryFile('w') as config:
        server = 'http://127.0.0.1:%d' % api.server_port
        json.dump({'apiVersion': 'v1', 'kind': 'Config', 'current-context': 'fake',
                   'contexts': [{'name': 'fake', 'context': {'cluster': 'fake'}}],
                   'clusters': [{'name': 'fake', 'cluster': {'server': server}}]}, config)
        config.flush()
        threading.Thread(target=api.serve_forever, args=(0.05,), daemon=True).start()
        try:
            options = ('--is-upgrade', '--dry-run=server', '--kubeconfig', config.name, '--namespace', 'trial')
            return render(values or {}, chart=chart, options=options)
        finally:
            api.shutdown()


class ChartTests(unittest.TestCase):
    def test_install_notes_use_the_configured_local_port(self):
        # `helm template` omits NOTES.txt and `helm install --dry-run` wants a cluster (the caller's
        # kubeconfig), so a copy of the chart renders the notes into one template.
        with tempfile.TemporaryDirectory() as folder:
            chart = package(folder)
            (chart / 'templates/notes.yaml').write_text(
                'notes: {{ include (print $.Template.BasePath "/NOTES.txt") . | quote }}\n')
            for origin, expected in [('http://localhost:18081', '18081:80'),
                                     ('http://localhost', '80:80')]:
                result = subprocess.run([HELM, 'template', 'lumen-test', str(chart),
                                         '--show-only', 'templates/notes.yaml',
                                         '--set-string', 'server.origin='+origin],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('port-forward service/lumen-test-web '+expected, result.stdout)
                self.assertIn('Server backup', result.stdout)
                self.assertNotIn('lumen-updater offer', result.stdout)

    def test_external_dockerfiles_have_no_internal_registry_base(self):
        for name in ('Dockerfile', 'Dockerfile.web', 'Dockerfile.code-runtime', 'rest-server/Dockerfile'):
            text = (ROOT.parent / name).read_text()
            bases = re.findall(r'^FROM\s+(?:--platform=\S+\s+)?(\S+)', text, re.MULTILINE)
            self.assertTrue(bases, name)
            self.assertFalse(any(base.startswith('git.example.com/') for base in bases), name)

    def test_registry_example_pins_every_own_image(self):
        result = render(yaml.safe_load((ROOT / 'examples/values-registry.yaml').read_text()))
        self.assertEqual(result.returncode, 0, result.stderr)
        images = set(re.findall(r'^\s+image: "([^"]+)"', result.stdout, re.MULTILINE))
        own = [image for image in images if not image.startswith('postgres:')]
        self.assertEqual(len(own), 4)
        for image in own:
            self.assertRegex(image, r'^git\.example\.com/lumen/[a-z-]+@sha256:[a-f0-9]{64}$')

    def documents(self, values=None):
        result = render(values or VALUES)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [d for d in yaml.safe_load_all(result.stdout) if d]

    def test_missing_origin_still_fails_and_empty_images_use_the_source_defaults(self):
        result = render({'server': {'origin': ''}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('origin', result.stderr)
        result = render({'images': {'api': '', 'web': '', 'code': ''}})
        self.assertEqual(result.returncode, 0, result.stderr)
        for image in ('lumen-server-api:local', 'lumen-server-web:local', 'lumen-code-runtime:local',
                      'postgres:18.7-bookworm@sha256:', 'lumen-rest-server:local'):
            self.assertIn(image, result.stdout)
        self.assertNotIn('updater', result.stdout)

    def test_upgrade_keeps_running_images_only_with_an_existing_service(self):
        def workload(**images):
            containers = [dict(name=name, image=image) for name, image in images.items()]
            return dict(spec=dict(template=dict(spec=dict(containers=containers))))

        def running(**images):
            return {'statefulsets/lumen-test-app': workload(sidecar='ignore:me', api=images['api'], web=images['web'],
                                                            **{'code-runtime': images['code']}),
                    'statefulsets/lumen-test-db': workload(postgres=images['db']),
                    'deployments/lumen-test-backups': workload(**{'rest-server': images['rest']})}

        def rendered(chart, objects, values=None):
            result = upgrade(chart, objects, values)
            self.assertEqual(result.returncode, 0, result.stderr)
            return set(re.findall(r'^\s+image: "([^"]+)"', result.stdout, re.MULTILINE))

        live = {part: f'registry.test/lumen/{part}@sha256:' + '9' * 64
                for part in ('api', 'web', 'code', 'rest', 'db', 'updater')}
        # What a source or registry installation runs: the service cannot tell the version of any of these.
        foreign = dict(api='lumen-server-api:local', web='other.test/lumen/web@sha256:' + '9' * 64,
                       code='registry.test/lumen-other/code@sha256:' + '9' * 64, rest='lumen-rest-server:local',
                       db='postgres:18.7-bookworm@sha256:' + '9' * 64)
        with tempfile.TemporaryDirectory() as folder:
            chart = package(folder)
            objects = running(**live)
            self.assertEqual(rendered(chart, objects), set(IMAGES.values()))
            service = {'deployments/lumen-test-updater': workload(updater=live['updater'])}
            objects.update(service)
            self.assertEqual(rendered(chart, objects), set(live.values()))
            self.assertEqual(rendered(chart, objects, {'images': {'web': 'custom:web'}}),
                             set(live.values()) - {live['web']} | {'custom:web'})
            objects = dict(running(**foreign), **{'deployments/lumen-test-updater': workload(updater='other:service')})
            self.assertEqual(rendered(chart, objects), set(IMAGES.values()))
            self.assertIn(foreign['web'], rendered(chart, objects, {'updater': {'registry': 'other.test/lumen'}}))
            # The source chart with the service off names no registry: nothing to compare with, the running ones stay.
            self.assertEqual(rendered(CHART, objects), set(foreign.values()))

    def test_busy_blocks_upgrade_even_when_turning_the_service_off(self):
        app = {'metadata': {'annotations': {'org.lumen.busy': 'operation'}}}
        with tempfile.TemporaryDirectory() as folder:
            result = upgrade(package(folder), {'statefulsets/lumen-test-app': app}, {'updater': {'enabled': False}})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Wait for the current Lumen operation to finish', result.stderr)

    def test_package_supplies_the_images_and_update_service(self):
        with tempfile.TemporaryDirectory() as folder:
            chart = package(folder)
            values = {'diagnostics': {'enabled': True, 'origin': 'https://other.test', 'existingSecret': 'diag'}}
            result = render(values, chart=chart)
            self.assertEqual(result.returncode, 0, result.stderr)
            docs = {(d['kind'], d['metadata']['name']): d for d in yaml.safe_load_all(result.stdout) if d}
            for kind, part, roles in [
                ('StatefulSet', 'app', ['api', 'api', 'api', 'api', 'code_runtime', 'web']),
                ('StatefulSet', 'db', ['db']), ('Deployment', 'backups', ['rest']),
                ('Deployment', 'updater', ['updater']), ('Deployment', 'diagnostics', ['web', 'api']),
                ('Pod', 'test', ['api', 'api']),
            ]:
                spec = docs[kind, 'lumen-test-' + part]['spec']
                pod = spec if kind == 'Pod' else spec['template']['spec']
                containers = pod.get('initContainers', []) + pod['containers']
                self.assertEqual([c['image'] for c in containers], [IMAGES[r] for r in roles], part)
            config = docs['ConfigMap', 'lumen-test-updater']['data']
            self.assertEqual(config['installed-release.json'], (chart / 'installed-release.json').read_text())
            self.assertEqual(config['release.pub'], (chart / 'release.pub').read_text())
            self.assertEqual(json.loads(config['update-source.json']), json.loads((chart / 'update-source.json').read_text()))
            self.assertNotIn('LUMEN_UPDATER_TOKEN', result.stdout)
            self.assertNotIn('Secret', {kind for kind, _ in docs})
            pod = docs['Deployment', 'lumen-test-updater']['spec']['template']
            ref = next(e for e in pod['spec']['containers'][0]['env'] if e['name'] == 'LUMEN_SECRET_KEY')
            self.assertEqual(ref['valueFrom']['secretKeyRef'], {'name': 'lumen-test-secret', 'key': 'LUMEN_SECRET_KEY'})
            checksum = pod['metadata']['annotations']['checksum/settings']
            (chart / 'installed-release.json').write_text(config['installed-release.json'].replace('test', 'changed'))
            changed = render(values, chart=chart)
            self.assertEqual(changed.returncode, 0, changed.stderr)
            self.assertNotIn(checksum, changed.stdout)

    def test_operator_settings_win_over_the_package(self):
        with tempfile.TemporaryDirectory() as folder:
            chart = package(folder)
            result = render({'updater': {'enabled': False}}, chart=chart)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('updater', result.stdout)
            self.assertIn(IMAGES['api'], result.stdout)
            result = render({'images': {'api': 'custom:api'}, 'updater': {'image': 'custom:service',
                             'existingSecret': 'custom-token', 'channel': 'https://other.test/release'}}, chart=chart)
            self.assertEqual(result.returncode, 0, result.stderr)
            for image in ('custom:api', 'custom:service', 'https://other.test/release'):
                self.assertIn(image, result.stdout)
            self.assertNotIn(IMAGES['api'], result.stdout)
            self.assertEqual(result.stdout.count('custom-token'), 3)
            self.assertNotIn('https://updates.test/stable', result.stdout)

    def test_an_existing_server_secret_also_works_without_a_token(self):
        values = dict(VALUES, updater={'enabled': True, 'registry': 'registry.test/lumen', 'publicKey': 'test'})
        service = next(d for d in self.documents(values) if d['kind'] == 'Deployment'
                       and d['metadata']['name'] == 'lumen-test-updater')
        container = service['spec']['template']['spec']['containers'][0]
        env = {e['name']: e for e in container['env']}
        self.assertNotIn('LUMEN_UPDATER_TOKEN', env)
        self.assertEqual(env['LUMEN_SECRET_KEY']['valueFrom']['secretKeyRef']['name'], 'lumen-test-secrets')
        self.assertEqual(container['image'], 'lumen-server-updater:local')

    def test_defaults_need_no_values_file_and_keep_tokens_out_of_runtime_containers(self):
        first, second = render({}), render({})
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        docs = list(filter(None, yaml.safe_load_all(first.stdout)))
        app = next(d for d in docs if d['kind'] == 'StatefulSet'
                   and d['metadata']['name'].endswith('-app'))
        pod = app['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertFalse(any(d['kind'] in ('Secret', 'ClusterRole', 'ClusterRoleBinding')
                             for d in docs))
        self.assertFalse(any(d['kind'] == 'Ingress' for d in docs))
        token_volume = next(v['name'] for v in pod['volumes'] if 'projected' in v)
        self.assertTrue(any(m['name'] == token_volume
                            for m in pod['initContainers'][0]['volumeMounts']))
        self.assertFalse(any(m['name'] == token_volume for c in pod['containers']
                             for m in c['volumeMounts']))
        for c in pod['containers'][:2]:
            env = {e['name']: e for e in c['env']}
            self.assertEqual(env['LUMEN_ORIGIN']['value'], 'http://localhost:18080')
            self.assertEqual(env['LUMEN_COOKIE_SECURE']['value'], 'false')
            self.assertEqual(env['LUMEN_SECRET_KEY']['valueFrom']['secretKeyRef']['name'],
                             'lumen-test-secret')
            self.assertNotIn('optional', env['LUMEN_SECRET_KEY']['valueFrom']['secretKeyRef'])
        role = next(d for d in docs if d['kind'] == 'Role')
        self.assertEqual(role['rules'], [
            {'apiGroups': [''], 'resources': ['secrets'], 'resourceNames': ['lumen-test-secret'],
             'verbs': ['get']},
            {'apiGroups': [''], 'resources': ['secrets'], 'verbs': ['create']},
        ])

    def test_the_update_service_is_off_by_default_and_works_in_its_own_namespace(self):
        self.assertNotIn('updater', render(VALUES).stdout)
        values = copy.deepcopy(VALUES)
        values['updater'] = {
            'enabled': True, 'existingSecret': 'lumen-word', 'registry': 'registry.example.invalid/lumen',
            'image': 'registry.example.invalid/lumen/server-updater@sha256:' + 'a' * 64,
            'publicKey': '-----BEGIN PUBLIC KEY-----\nexample\n-----END PUBLIC KEY-----\n'}
        docs = self.documents(values)
        named = {(d['kind'], d['metadata']['name']): d for d in docs}
        # The built-in role for working in one namespace: a right a later version needs is there already, and nothing
        # reaches beyond the namespace.
        # Its own name: Kubernetes refuses to point an existing binding at another role, so `helm upgrade` of an
        # installation that had the earlier one would fail on the same name.
        binding = named[('RoleBinding', 'lumen-test-updater-edit')]
        self.assertEqual(binding['roleRef'],
                         {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'ClusterRole', 'name': 'edit'})
        self.assertEqual(binding['subjects'],
                         [{'kind': 'ServiceAccount', 'name': 'lumen-test-updater', 'namespace': 'default'}])
        self.assertIn(('ServiceAccount', 'lumen-test-updater'), named)
        self.assertNotIn(('Role', 'lumen-test-updater'), named)
        self.assertFalse(any(d['kind'] in ('ClusterRole', 'ClusterRoleBinding') for d in docs))

        deployment = named[('Deployment', 'lumen-test-updater')]['spec']
        self.assertEqual(deployment['strategy']['rollingUpdate'], {'maxSurge': 1, 'maxUnavailable': 0})
        pod = deployment['template']['spec']
        self.assertTrue(pod['securityContext']['runAsNonRoot'])
        # A restart of the node leaves the rights of the backup key alone.
        self.assertEqual(pod['securityContext']['fsGroupChangePolicy'], 'OnRootMismatch')
        container = pod['containers'][0]
        self.assertTrue(container['securityContext']['readOnlyRootFilesystem'])
        self.assertEqual(container['resources']['limits'], {'cpu': '200m', 'memory': '1Gi'})
        self.assertIn('podAffinity', pod['affinity'])
        # The holding page is behind the web Service once it points here: its port is the one that Service names.
        web = named[('Service', 'lumen-test-web')]['spec']
        self.assertIn(web['ports'][0]['targetPort'], [p['containerPort'] for p in container['ports']])
        app = named[('StatefulSet', 'lumen-test-app')]['spec']
        self.assertNotEqual(deployment['selector']['matchLabels'], app['selector']['matchLabels'])
        self.assertEqual(web['selector'], app['selector']['matchLabels'])
        told = {c['name'] for c in app['template']['spec']['containers']
                if any(e['name'] == 'LUMEN_UPDATER_TOKEN' for e in c.get('env', []))}
        self.assertEqual(told, {'api', 'worker'})

        backups = named[('Deployment', 'lumen-test-backups')]['spec']['template']['spec']
        affinity = backups['affinity']['podAffinity']
        self.assertNotIn('requiredDuringSchedulingIgnoredDuringExecution', affinity)
        terms = affinity['preferredDuringSchedulingIgnoredDuringExecution']
        self.assertIn({'weight': 100, 'podAffinityTerm': {
            'topologyKey': 'kubernetes.io/hostname', 'labelSelector': app['selector']}}, terms)
        for resources, work in (({'limits': {'cpu': '2'}}, 12345), (None, 0)):
            custom = copy.deepcopy(values)
            custom['updater'].update(backupResources=resources, backupWorkBytes=work)
            service = next(d for d in self.documents(custom) if d['kind'] == 'Deployment'
                           and d['metadata']['name'] == 'lumen-test-updater')
            env = {e['name']: e.get('value') for e in service['spec']['template']['spec']['containers'][0]['env']}
            self.assertEqual(json.loads(env['LUMEN_BACKUP_RESOURCES']), resources)
            self.assertEqual(env['LUMEN_BACKUP_WORK_BYTES'], str(work))
        for missing in ('registry', 'publicKey'):
            with self.subTest(missing=missing):
                broken = copy.deepcopy(values)
                broken['updater'][missing] = ''
                result = render(broken)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(missing, result.stderr)

    def test_cookie_security_follows_origin_and_can_be_overridden(self):
        for override, expected in [(None, 'true'), (False, 'false')]:
            values = copy.deepcopy(VALUES)
            values['server']['cookieSecure'] = override
            app = next(d for d in self.documents(values) if d['kind'] == 'StatefulSet'
                       and d['metadata']['name'].endswith('-app'))
            env = {e['name']: e for e in app['spec']['template']['spec']['containers'][0]['env']}
            self.assertEqual(env['LUMEN_COOKIE_SECURE']['value'], expected)

    def test_the_worker_chooses_its_places_unless_the_installation_names_a_number(self):
        def places(**changes):
            app = next(d for d in self.documents({**VALUES, **changes}) if d['kind'] == 'StatefulSet'
                       and d['metadata']['name'].endswith('-app'))
            worker = next(c for c in app['spec']['template']['spec']['containers'] if c['name'] == 'worker')
            return [e['value'] for e in worker['env'] if e['name'] == 'LUMEN_JOB_CONCURRENCY']

        self.assertEqual(places(), [])
        self.assertEqual(places(jobConcurrency=8), ['8'])
        self.assertEqual(places(extraEnv=[{'name': 'LUMEN_JOB_CONCURRENCY', 'value': '2'}]), ['2'])
        self.assertNotEqual(render({**VALUES, 'jobConcurrency': 65}).returncode, 0)

    def test_render_is_deterministic_and_does_not_generate_credentials(self):
        first, second = render(VALUES), render(VALUES)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertNotIn('git.example.com', first.stdout)
        self.assertFalse(any(d['kind'] in ('Secret', 'Role', 'ClusterRole', 'RoleBinding',
                                          'ClusterRoleBinding') for d in self.documents()))

    def test_the_native_owner_runs_every_server_process(self):
        app = next(d for d in self.documents() if d['kind'] == 'StatefulSet'
                   and d['metadata']['name'].endswith('-app'))
        pod = app['spec']['template']['spec']
        containers = {c['name']: c for c in pod['containers']}
        native = '/usr/local/bin/lumen-backend'
        self.assertEqual(containers['api']['command'], [native, 'api'])
        self.assertEqual(containers['api']['ports'], [{'name': 'api', 'containerPort': 8090}])
        self.assertEqual(containers['worker']['command'], [native, 'worker'])
        self.assertEqual(containers['worker']['livenessProbe']['exec']['command'], [native, 'worker', '--health'])
        self.assertEqual(containers['code-runtime']['livenessProbe']['exec']['command'],
                         [native, 'code-runtime', '--health'])
        self.assertEqual([c['name'] for c in pod['initContainers']], ['initialize', 'migrate'])
        self.assertEqual(pod['initContainers'][0]['command'], [native, 'chart-init'])
        self.assertEqual(pod['initContainers'][1]['command'], [native, 'migrate'])
        test = next(d for d in self.documents() if d['kind'] == 'Pod')
        self.assertEqual([c['command'] for c in test['spec']['containers']], [
            [native, 'probe', 'http://lumen-test-web/', '--status', '200', '--contains', '<div id="root">'],
            [native, 'probe', 'http://lumen-test-web/api/me', '--status', '401']])
        # No container, init container, probe or test of the chart starts Python, and no script ships with it.
        every = pod['initContainers'] + pod['containers'] + test['spec']['containers']
        commands = [(c.get('command') or []) + (c.get('args') or []) for c in every]
        commands += [probe['exec']['command'] for c in every
                     for probe in (c.get('livenessProbe'), c.get('readinessProbe'), c.get('startupProbe'))
                     if probe and 'exec' in probe]
        self.assertFalse([word for command in commands for word in command if 'python' in word.lower()])
        self.assertFalse(any(command[0] != native for command in commands if command))
        self.assertFalse(any(d['kind'] == 'ConfigMap' for d in self.documents()))
        self.assertNotIn('python', render(VALUES).stdout.lower())
        self.assertFalse(list((CHART / 'files').glob('*')))
        scratch = next(v for v in pod['volumes'] if v['name'] == 'compose-scratch')
        self.assertEqual(scratch['emptyDir']['medium'], 'Memory')

    def test_code_never_gets_database_master_key_or_unrelated_data(self):
        app = next(d for d in self.documents() if d['kind'] == 'StatefulSet'
                   and d['metadata']['name'].endswith('-app'))
        pod = app['spec']['template']['spec']
        containers = {c['name']: c for c in pod['containers']}
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['securityContext']['seccompProfile']['type'], 'RuntimeDefault')
        for c in containers.values():
            self.assertFalse(c['securityContext']['allowPrivilegeEscalation'])
            self.assertTrue(c['securityContext']['readOnlyRootFilesystem'])
            self.assertNotIn('privileged', c['securityContext'])
        for role in ('api', 'worker'):
            env = {e['name']: e for e in containers[role]['env']}
            for name in ('PGPASSWORD', 'LUMEN_SECRET_KEY', 'LUMEN_SETUP_TOKEN'):
                self.assertEqual(env[name]['valueFrom']['secretKeyRef']['name'], 'lumen-test-secrets')
            self.assertNotIn('password', env['LUMEN_DATABASE_URL']['value'])
        code = containers['code-runtime']
        self.assertEqual({e['name'] for e in code['env']},
                         {'LUMEN_CODE_ROOT', 'LUMEN_CODE_RUNTIME_TOKEN_FILE'})
        self.assertEqual({m['mountPath'] for m in code['volumeMounts']},
                         {'/code-projects', '/runtime-key', '/tmp'})
        self.assertTrue(next(m for m in code['volumeMounts']
                             if m['mountPath'] == '/runtime-key')['readOnly'])
        self.assertFalse(any('hostPath' in v for v in pod['volumes']))
        self.assertEqual(containers['web']['env'][-1]['value'], '127.0.0.1:8090')

    def test_data_survives_uninstall_and_backends_are_internal(self):
        docs = self.documents()
        pvcs = [d for d in docs if d['kind'] == 'PersistentVolumeClaim']
        self.assertEqual(len(pvcs), 3)
        self.assertTrue(all(d['metadata']['annotations']['helm.sh/resource-policy'] == 'keep'
                            for d in pvcs))
        self.assertTrue(all(d['spec']['type'] == 'ClusterIP'
                            for d in docs if d['kind'] == 'Service'))
        policies = [d for d in docs if d['kind'] == 'NetworkPolicy']
        self.assertEqual(len(policies), 2)
        for policy in policies:
            source = policy['spec']['ingress'][0]['from'][0]['podSelector']['matchLabels']
            self.assertEqual(source['app.kubernetes.io/instance'], 'lumen-test')
            self.assertEqual(source['app.kubernetes.io/component'], 'app')

    def test_origin_selects_ingress_host_and_tls_without_hardcoded_domain(self):
        ingress = next(d for d in self.documents() if d['kind'] == 'Ingress')
        self.assertEqual(ingress['spec']['rules'][0]['host'], 'lumen.example.invalid')
        self.assertEqual(ingress['spec']['tls'][0]['hosts'], ['lumen.example.invalid'])
        values = copy.deepcopy(VALUES)
        values['ingress'] = {'enabled': True}
        values.update(ingress={'enabled': False})
        values['server'] = {'origin': 'http://localhost:18080', 'cookieSecure': False}
        docs = self.documents(values)
        self.assertFalse(any(d['kind'] == 'Ingress' for d in docs))

    def test_long_release_names_and_operator_placement_are_valid(self):
        values = copy.deepcopy(VALUES)
        values['tolerations'] = [{'key': 'lumen', 'operator': 'Exists', 'effect': 'NoSchedule'}]
        values['affinity'] = {'nodeAffinity': {'preferredDuringSchedulingIgnoredDuringExecution': []}}
        for d in self.documents(values):
            if d['kind'] in ('StatefulSet', 'Deployment'):
                pod = d['spec']['template']['spec']
                self.assertEqual(pod['tolerations'], values['tolerations'])
                self.assertEqual(pod['affinity'], values['affinity'])
        result = render(values, 'a' * 53)
        self.assertEqual(result.returncode, 0, result.stderr)
        for d in yaml.safe_load_all(result.stdout):
            if d:
                self.assertLessEqual(len(d['metadata']['name']), 63)

    def test_preview_is_separate_and_managed_env_cannot_be_duplicated(self):
        values = copy.deepcopy(VALUES)
        values['ingress'] = {'enabled': True}
        values['server']['previewOrigin'] = 'https://preview.example.invalid'
        ingress = next(d for d in self.documents(values) if d['kind'] == 'Ingress')
        self.assertEqual(ingress['spec']['rules'][1]['host'], '*.preview.example.invalid')
        self.assertIn('*.preview.example.invalid', ingress['spec']['tls'][0]['hosts'])
        values['server']['origin'] = 'http://lumen.example.invalid'
        ingress = next(d for d in self.documents(values) if d['kind'] == 'Ingress')
        self.assertEqual(ingress['spec']['tls'][0]['hosts'], ['*.preview.example.invalid'])
        values['server']['origin'] = VALUES['server']['origin']
        values['server']['previewOrigin'] = values['server']['origin']
        result = render(values)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('different hostname', result.stderr)
        values = copy.deepcopy(VALUES)
        values['extraEnv'] = [{'name': 'LUMEN_SECRET_KEY', 'value': 'must-not-be-used'}]
        self.assertNotEqual(render(values).returncode, 0)


if __name__ == '__main__':
    unittest.main()
