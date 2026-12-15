import json
import sys
import unittest
from pathlib import Path
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import onboarding_profile
import portainer
import render
import copy

class OnboardingTests(unittest.TestCase):
    def test_only_authorized_routes_and_health(self):
        output = onboarding_profile.outputs()
        registry = json.loads(output['config/onboarding/services.json'])
        otlp = {'diddifree-id', 'diddigo', 'diddisend', 'diddipay', 'diddifood',
                'diddifree-backoffice', 'diddishop', 'diddirewards', 'diddisupport',
                'diddicomms', 'diddifiles'}
        metrics = {'diddifree-id', 'diddigo', 'diddisend', 'diddipay', 'diddifood',
                   'diddifree-backoffice', 'diddicomms', 'diddirewards', 'diddisupport', 'diddifiles'}
        health = metrics | {'diddifiles', 'diddisupport', 'diddimap', 'diddishop', 'diddirewards'}
        for s in registry['services']:
            if s['id'] == 'synthetic':
                continue
            self.assertEqual(s['otlp']['enabled'], s['id'] in otlp, s['id'])
            self.assertEqual(s['metrics']['enabled'], s['id'] in metrics, s['id'])
            self.assertEqual(s['health']['enabled'], s['id'] in health, s['id'])
            self.assertEqual(s['logs']['enabled'], s['id'] == 'diddifree-id', s['id'])
            self.assertEqual(s['state'], 'inventoried')
            for signal in ('logs', 'traces'):
                route = 'location = /otlp/' + s['id'] + '/v1/' + signal
                self.assertEqual(route in output['config/onboarding/nginx.conf'], s['id'] in otlp, route)
        self.assertEqual(output['config/onboarding/nginx.conf'].count('location = /synthetic-test'), 1)
        self.assertIn('http://diddi-observe-alloy-1:4402', output['config/onboarding/nginx.conf'])
        self.assertNotIn('http://alloy:', output['config/onboarding/nginx.conf'])
        self.assertIn('diddi-observe-blackbox-1:9115', output['config/onboarding/prometheus.yaml'])

    def test_modules_are_collected_over_https_only(self):
        registry = json.loads(onboarding_profile.outputs()['config/onboarding/services.json'])
        for s in registry['services']:
            if s['id'] == 'synthetic':
                continue
            for signal in ('metrics', 'health'):
                if s[signal]['enabled']:
                    self.assertTrue(s[signal]['url'].startswith('https://'), s['id'])

    def test_http_is_ingestion_only_and_published_on_dedicated_port(self):
        nginx = onboarding_profile.outputs()['config/onboarding/nginx.conf']
        private = nginx[nginx.index('    listen 8080;'):]
        self.assertIn('auth_basic_user_file /etc/nginx/auth/diddisend.htpasswd', private)
        self.assertIn('location / { return 404; }', private)
        self.assertNotIn('grafana', private)
        config = yaml.safe_load(portainer.render())
        gateway = config['services']['gateway']
        self.assertNotIn('ports', gateway)
        self.assertEqual(gateway['expose'], ['8443', '8080'])
        self.assertIn('nginx-proxy-manager_default', gateway['networks'])
        self.assertTrue(config['networks']['nginx-proxy-manager_default']['external'])

    def test_network_scope(self):
        cfg = yaml.safe_load(portainer.render())
        for name, s in cfg['services'].items():
            if name in ('prometheus','blackbox','gateway'):
                self.assertIn('source-id', s['networks'])
                self.assertIn('source-send', s['networks'])
            else:
                self.assertNotIn('source-id', s.get('networks', []))
                self.assertNotIn('source-send', s.get('networks', []))

    def test_public_http_exception_is_staging_only(self):
        registry = json.loads(onboarding_profile.outputs()['config/onboarding/services.json'])
        go = next(s for s in registry['services'] if s['id'] == 'diddigo')
        go['metrics'].update(url='http://203.0.113.10:18000/metrics', public_http_mvp=True)
        render.validate(registry)
        go['environment'] = 'production'
        with self.assertRaises(ValueError):
            render.validate(registry)
        go['environment'] = 'staging'
        go['metrics'].pop('public_http_mvp')
        with self.assertRaises(ValueError):
            render.validate(registry)

    def test_generated_current(self):
        for name, content in onboarding_profile.outputs().items():
            self.assertEqual((onboarding_profile.ROOT / name).read_text(), content)

    def test_id_file_scope_and_storage(self):
        registry = json.loads(onboarding_profile.outputs()['config/onboarding/services.json'])
        identity = next(s for s in registry['services'] if s['id'] == 'diddifree-id')
        self.assertEqual([s['path'] for s in identity['logs']['sources']],
                         ['/var/log/diddifree/observability-api.jsonl', '/var/log/diddifree/observability-worker.jsonl'])
        cfg = yaml.safe_load(portainer.render())
        alloy = cfg['services']['alloy']
        self.assertIn('id-observability-logs:/var/log/diddifree:ro', alloy['volumes'])
        self.assertIn('alloy-data:/var/lib/alloy', alloy['volumes'])
        self.assertIn('--storage.path=/var/lib/alloy', alloy['command'])
        self.assertNotIn('docker.sock', portainer.render())
        identity['logs']['sources'][0]['path'] += '.1'
        with self.assertRaises(ValueError):
            render.validate(registry)

    def test_shared_redis_exporters_scraped_on_private_network_only(self):
        prom = yaml.safe_load(onboarding_profile.outputs()['config/onboarding/prometheus.yaml'])
        jobs = {j['job_name']: j for j in prom['scrape_configs']}
        for name in ('service-diddi-general-redis-events', 'service-diddi-general-redis-cache'):
            self.assertNotIn('authorization', jobs[name])
            self.assertTrue(jobs[name]['static_configs'][0]['targets'][0].endswith(':9121'))
        cfg = yaml.safe_load(portainer.render())
        self.assertIn('source-redis', cfg['services']['prometheus']['networks'])
        for name in ('gateway', 'blackbox', 'grafana', 'loki', 'tempo', 'alloy'):
            self.assertNotIn('source-redis', cfg['services'][name]['networks'])

    def test_support_worker_scraped_on_private_network_only(self):
        cfg = yaml.safe_load(onboarding_profile.outputs()['config/onboarding/prometheus.yaml'])
        job = next(j for j in cfg['scrape_configs'] if j['job_name'] == 'service-diddisupport-worker')
        self.assertNotIn('authorization', job)
        self.assertEqual(job['static_configs'][0]['targets'], ['diddi-support-support-outbox-worker-1:9105'])
        compose = yaml.safe_load(portainer.render())
        self.assertIn('diddi-support_default', compose['services']['prometheus']['networks'])
        self.assertTrue(compose['networks']['diddi-support_default']['external'])
        for name, service in compose['services'].items():
            if name != 'prometheus':
                self.assertNotIn('diddi-support_default', service.get('networks', []), name)
