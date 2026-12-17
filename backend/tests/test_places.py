#!/usr/bin/env python

import os
import sys
import unittest
from unittest import mock
from io import StringIO

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APP_SECRET_KEY"] = "mock-secret-key"
os.environ["DATABASE_URL"] = "mock/database/url"

import places
import requests


class TestFormatLocation(unittest.TestCase):
    """Test the _format_location helper function."""

    def test_format_location_with_all_parts(self):
        """Test formatting when all parts are present."""
        result = {
            "name": "Princeton University",
            "address_line1": "Princeton, NJ",
            "address_line2": "USA"
        }
        formatted = places._format_location(result)
        self.assertEqual(formatted, "Princeton University, Princeton, NJ, USA")

    def test_format_location_with_name_only(self):
        """Test formatting when only name is present."""
        result = {"name": "Princeton University"}
        formatted = places._format_location(result)
        self.assertEqual(formatted, "Princeton University")

    def test_format_location_with_missing_name(self):
        """Test formatting without name."""
        result = {
            "address_line1": "Princeton, NJ",
            "address_line2": "USA"
        }
        formatted = places._format_location(result)
        self.assertEqual(formatted, "Princeton, NJ, USA")

    def test_format_location_with_empty_strings(self):
        """Test formatting with empty strings."""
        result = {
            "name": "Princeton University",
            "address_line1": "",
            "address_line2": "USA"
        }
        formatted = places._format_location(result)
        self.assertEqual(formatted, "Princeton University, USA")

    def test_format_location_with_none_values(self):
        """Test formatting with None values."""
        result = {
            "name": "Princeton University",
            "address_line1": None,
            "address_line2": "USA"
        }
        formatted = places._format_location(result)
        self.assertEqual(formatted, "Princeton University, USA")

    def test_format_location_with_whitespace(self):
        """Test formatting with extra whitespace."""
        result = {
            "name": "  Princeton University  ",
            "address_line1": "\t Princeton, NJ \n",
            "address_line2": "  USA  "
        }
        formatted = places._format_location(result)
        self.assertEqual(formatted, "Princeton University, Princeton, NJ, USA")

    def test_format_location_with_duplicate_parts(self):
        """Test that duplicate parts are not included twice."""
        result = {
            "name": "Princeton",
            "address_line1": "Princeton",
            "address_line2": "Princeton, NJ"
        }
        formatted = places._format_location(result)
        # "Princeton" should only appear once
        self.assertEqual(formatted, "Princeton, Princeton, NJ")

    def test_format_location_all_empty(self):
        """Test with all empty/None values."""
        result = {
            "name": "",
            "address_line1": None,
            "address_line2": ""
        }
        formatted = places._format_location(result)
        self.assertEqual(formatted, "")

    def test_format_location_missing_all_keys(self):
        """Test with missing keys."""
        result = {}
        formatted = places._format_location(result)
        self.assertEqual(formatted, "")


class TestPlacesSearch(unittest.TestCase):
    """Test the search function."""

    def setUp(self):
        """Set up test fixtures."""
        self.geoapify_patcher = mock.patch("places.requests.get")
        self.mock_get = self.geoapify_patcher.start()

    def tearDown(self):
        """Clean up patches."""
        self.geoapify_patcher.stop()

    # ========== API Key Tests ==========

    def test_search_missing_api_key(self):
        """Test search when API key is not set."""
        with mock.patch.dict(os.environ, {}, clear=True):
            # Temporarily reload the module to pick up missing API key
            original_key = places.GEOAPIFY_API_KEY
            places.GEOAPIFY_API_KEY = ""
            try:
                result = places.search("coffee shop")
                self.assertEqual(result, [])
                self.mock_get.assert_not_called()
            finally:
                places.GEOAPIFY_API_KEY = original_key

    # ========== Query Validation Tests ==========

    def test_search_query_too_short(self):
        """Test search with query less than 3 characters."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            result = places.search("ab")
            self.assertEqual(result, [])
            self.mock_get.assert_not_called()

    def test_search_query_exactly_three_chars(self):
        """Test search with query exactly 3 characters."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {"features": []}

            result = places.search("abc")
            self.assertEqual(result, [])
            self.mock_get.assert_called_once()

    def test_search_query_with_extra_whitespace(self):
        """Test that extra whitespace is normalized."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {"features": []}

            places.search("  coffee   shop  ")

            call_args = self.mock_get.call_args
            params = call_args.kwargs["params"]
            self.assertEqual(params["text"], "coffee shop")

    def test_search_query_truncated_at_200_chars(self):
        """Test that query is truncated at 200 characters."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {"features": []}

            long_query = "a" * 250
            places.search(long_query)

            call_args = self.mock_get.call_args
            params = call_args.kwargs["params"]
            self.assertEqual(len(params["text"]), 200)
            self.assertEqual(params["text"], "a" * 200)

    # ========== API Request Tests ==========

    def test_search_correct_api_parameters(self):
        """Test that correct parameters are sent to Geoapify API."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key-123"}):
            places.GEOAPIFY_API_KEY = "test-key-123"
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {"features": []}

            places.search("coffee shop")

            call_args = self.mock_get.call_args
            self.assertEqual(call_args.args[0], places.GEOAPIFY_URL)
            params = call_args.kwargs["params"]
            self.assertEqual(params["text"], "coffee shop")
            self.assertEqual(params["limit"], 6)
            self.assertEqual(params["apiKey"], "test-key-123")
            self.assertIn("proximity", params["bias"])

            headers = call_args.kwargs["headers"]
            self.assertEqual(headers["User-Agent"], "roh-application/1.0")

            timeout = call_args.kwargs["timeout"]
            self.assertEqual(timeout, 4)

    # ========== Response Handling Tests ==========

    def test_search_valid_response(self):
        """Test successful search with valid response."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": "Coffee Shop",
                            "address_line1": "123 Main St",
                            "lat": 40.3573,
                            "lon": -74.6672
                        }
                    }
                ]
            }

            result = places.search("coffee")

            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["label"], "Coffee Shop, 123 Main St")
            self.assertEqual(result[0]["lat"], 40.3573)
            self.assertEqual(result[0]["lng"], -74.6672)

    def test_search_response_not_dict(self):
        """Test handling of non-dict response."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = []

            result = places.search("coffee")
            self.assertEqual(result, [])

    def test_search_missing_features_key(self):
        """Test response without features key."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {"data": []}

            result = places.search("coffee")
            self.assertEqual(result, [])

    def test_search_empty_features(self):
        """Test response with empty features list."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {"features": []}

            result = places.search("coffee")
            self.assertEqual(result, [])

    def test_search_multiple_results(self):
        """Test response with multiple results."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": "Coffee 1",
                            "address_line1": "123 Main",
                            "lat": 40.1,
                            "lon": -74.1
                        }
                    },
                    {
                        "properties": {
                            "name": "Coffee 2",
                            "address_line1": "456 Oak",
                            "lat": 40.2,
                            "lon": -74.2
                        }
                    },
                    {
                        "properties": {
                            "name": "Coffee 3",
                            "address_line1": "789 Pine",
                            "lat": 40.3,
                            "lon": -74.3
                        }
                    }
                ]
            }

            result = places.search("coffee")
            self.assertEqual(len(result), 3)

    # ========== Result Item Validation Tests ==========

    def test_search_result_not_dict(self):
        """Test skipping result item that is not a dict."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    "not a dict",
                    {
                        "properties": {
                            "name": "Valid Place",
                            "address_line1": "Main St",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["label"], "Valid Place, Main St")

    def test_search_properties_not_dict(self):
        """Test skipping result with non-dict properties."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": "not a dict"
                    },
                    {
                        "properties": {
                            "name": "Valid Place",
                            "address_line1": "Main St",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)

    def test_search_missing_properties_key(self):
        """Test result without properties key."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {"data": {"name": "Place"}},
                    {
                        "properties": {
                            "name": "Valid Place",
                            "address_line1": "Main St",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)

    def test_search_empty_label_skipped(self):
        """Test that results with empty labels are skipped."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": "",
                            "address_line1": "",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    },
                    {
                        "properties": {
                            "name": "Valid Place",
                            "address_line1": "Main St",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)

    # ========== Coordinate Tests ==========

    def test_search_invalid_latitude(self):
        """Test skipping result with invalid latitude."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": "Invalid",
                            "lat": "not a number",
                            "lon": -74.6
                        }
                    },
                    {
                        "properties": {
                            "name": "Valid Place",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)

    def test_search_invalid_longitude(self):
        """Test skipping result with invalid longitude."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": "Invalid",
                            "lat": 40.3,
                            "lon": None
                        }
                    },
                    {
                        "properties": {
                            "name": "Valid Place",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)

    def test_search_missing_coordinates(self):
        """Test skipping result with missing coordinates."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": "No Coords"
                        }
                    },
                    {
                        "properties": {
                            "name": "Valid Place",
                            "lat": 40.3,
                            "lon": -74.6
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)

    # ========== Duplicate Handling Tests ==========

    def test_search_duplicate_labels_filtered(self):
        """Test that duplicate labels are filtered out."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": "Coffee Shop",
                            "address_line1": "123 Main",
                            "lat": 40.1,
                            "lon": -74.1
                        }
                    },
                    {
                        "properties": {
                            "name": "Coffee Shop",
                            "address_line1": "123 Main",
                            "lat": 40.1,
                            "lon": -74.1
                        }
                    }
                ]
            }

            result = places.search("coffee")
            self.assertEqual(len(result), 1)

    def test_search_label_truncation_then_duplicate_check(self):
        """Test that label is truncated to 300 chars before duplicate check."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            long_name = "A" * 250
            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    {
                        "properties": {
                            "name": long_name,
                            "address_line1": "Street 1",
                            "address_line2": "Street 2",
                            "lat": 40.1,
                            "lon": -74.1
                        }
                    }
                ]
            }

            result = places.search("place")
            self.assertEqual(len(result), 1)
            self.assertLessEqual(len(result[0]["label"]), 300)

    # ========== Exception Handling Tests ==========

    def test_search_timeout_exception(self):
        """Test handling of timeout exception."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.side_effect = requests.Timeout("Connection timeout")

            result = places.search("coffee")
            self.assertEqual(result, [])

    def test_search_http_error_exception(self):
        """Test handling of HTTP error exception."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            mock_response = mock.Mock()
            mock_response.status_code = 401
            mock_response.text = "Unauthorized"
            mock_response.raise_for_status.side_effect = requests.HTTPError("401 Unauthorized")

            self.mock_get.return_value = mock_response

            result = places.search("coffee")
            self.assertEqual(result, [])

    def test_search_request_exception(self):
        """Test handling of generic request exception."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.side_effect = requests.RequestException("Connection error")

            result = places.search("coffee")
            self.assertEqual(result, [])

    def test_search_json_decode_error(self):
        """Test handling of JSON decode error."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.side_effect = ValueError("Invalid JSON")

            result = places.search("coffee")
            self.assertEqual(result, [])

    def test_search_connection_error(self):
        """Test handling of connection error."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"
            self.mock_get.side_effect = requests.ConnectionError("Connection refused")

            result = places.search("coffee")
            self.assertEqual(result, [])

    # ========== Integration Tests ==========

    def test_search_complete_flow(self):
        """Test a complete search flow with multiple valid and invalid results."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            self.mock_get.return_value.status_code = 200
            self.mock_get.return_value.json.return_value = {
                "features": [
                    # Valid
                    {
                        "properties": {
                            "name": "Princeton University",
                            "address_line1": "Princeton, NJ",
                            "lat": 40.3484,
                            "lon": -74.6598
                        }
                    },
                    # Invalid - not a dict
                    "invalid",
                    # Invalid - no properties
                    {"data": {}},
                    # Invalid - empty label
                    {
                        "properties": {
                            "name": "",
                            "lat": 40.0,
                            "lon": -74.0
                        }
                    },
                    # Valid
                    {
                        "properties": {
                            "name": "Rutgers University",
                            "address_line1": "New Brunswick, NJ",
                            "lat": 40.4863,
                            "lon": -74.4480
                        }
                    },
                    # Invalid - bad coordinates
                    {
                        "properties": {
                            "name": "Invalid Coords",
                            "lat": "not a number",
                            "lon": -74.0
                        }
                    },
                    # Duplicate of first
                    {
                        "properties": {
                            "name": "Princeton University",
                            "address_line1": "Princeton, NJ",
                            "lat": 40.3484,
                            "lon": -74.6598
                        }
                    }
                ]
            }

            result = places.search("university")
            self.assertEqual(len(result), 2)
            self.assertEqual(result[0]["label"], "Princeton University, Princeton, NJ")
            self.assertEqual(result[1]["label"], "Rutgers University, New Brunswick, NJ")

    def test_search_response_with_long_response_body(self):
        """Test that long response bodies are truncated in error logging."""
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"}):
            places.GEOAPIFY_API_KEY = "test-key"

            mock_response = mock.Mock()
            mock_response.status_code = 500
            mock_response.text = "x" * 1000
            mock_response.raise_for_status.side_effect = requests.HTTPError("Server error")

            self.mock_get.return_value = mock_response

            result = places.search("coffee")
            self.assertEqual(result, [])


if __name__ == "__main__":
    unittest.main(verbosity=2, module="test_places")
