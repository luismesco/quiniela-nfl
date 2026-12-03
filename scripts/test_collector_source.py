"""Recuperación de la fuente pública. Autor: Luis Montañez Escobar."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from portal import collector


def response(status, data):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(data).encode()
    return result


class SourceRecoveryTests(unittest.TestCase):
    def test_espn_403_recovers_same_resource_and_parameters(self):
        params = {'season': 2026, 'seasontype': 2}
        data = {'season': {'year': 2026}, 'children': []}
        with patch.object(collector.requests, 'get', side_effect=[response(403, {}), response(200, data)]) as get:
            try:
                actual = collector.fetch('https://site.api.espn.com/apis/v2/sports/football/nfl/standings', params)
            except requests.HTTPError as error:
                self.fail(f'La fuente alternativa no se consultó: {error}')
        self.assertEqual(actual, data)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[1].args[0], 'https://site.web.api.espn.com/apis/v2/sports/football/nfl/standings')
        self.assertEqual(get.call_args_list[0].kwargs, get.call_args_list[1].kwargs)
        self.assertEqual(get.call_args_list[1].kwargs['params'], params)
        self.assertEqual(get.call_args_list[1].kwargs['verify'], collector.certifi.where())

    def test_success_keeps_original_source(self):
        with patch.object(collector.requests, 'get', return_value=response(200, {'events': []})) as get:
            self.assertEqual(collector.fetch(collector.ESPN), {'events': []})
        self.assertEqual(get.call_count, 1)

    def test_other_http_errors_propagate(self):
        with patch.object(collector.requests, 'get', return_value=response(500, {})) as get:
            with self.assertRaises(requests.HTTPError):
                collector.fetch(collector.ESPN)
        self.assertEqual(get.call_count, 1)

    def test_other_hosts_do_not_use_espn_recovery(self):
        with patch.object(collector.requests, 'get', return_value=response(403, {})) as get:
            with self.assertRaises(requests.HTTPError):
                collector.fetch('https://example.com/data')
        self.assertEqual(get.call_count, 1)

    def test_failed_alternative_propagates_without_loop(self):
        with patch.object(collector.requests, 'get', side_effect=[response(403, {}), response(403, {})]) as get:
            with self.assertRaises(requests.HTTPError):
                collector.fetch(collector.ESPN)
        self.assertEqual(get.call_count, 2)


if __name__ == '__main__':
    unittest.main()
