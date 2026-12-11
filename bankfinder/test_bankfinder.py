import math
import unittest

from bankfinder import (
    distance_in_metres,
    format_distance,
    latitude_to_pixel,
    longitude_to_pixel,
    parse_benches,
    parse_coordinates,
    pixel_to_coordinates,
)


class BankFinderHelpersTests(unittest.TestCase):
    def test_map_projection_round_trips_coordinates(self):
        original = (52.52, 13.405)
        x = longitude_to_pixel(original[1], 14)
        y = latitude_to_pixel(original[0], 14)

        latitude, longitude = pixel_to_coordinates(x, y, 14)

        self.assertAlmostEqual(latitude, original[0], places=7)
        self.assertAlmostEqual(longitude, original[1], places=7)

    def test_map_projection_clamps_latitude_at_mercator_limit(self):
        self.assertTrue(math.isfinite(latitude_to_pixel(90, 12)))
        self.assertEqual(latitude_to_pixel(90, 12), latitude_to_pixel(85.05112878, 12))

    def test_coordinate_search_parses_and_validates_input(self):
        self.assertEqual(parse_coordinates("52.52, 13.405"), (52.52, 13.405))
        self.assertIsNone(parse_coordinates("Berlin"))
        with self.assertRaises(ValueError):
            parse_coordinates("95, 13")

    def test_bench_parser_handles_nodes_and_ways_and_sorts_by_distance(self):
        result = parse_benches(
            {
                "elements": [
                    {
                        "type": "way",
                        "id": 2,
                        "center": {"lat": 52.521, "lon": 13.405},
                        "tags": {"amenity": "bench", "backrest": "yes"},
                    },
                    {
                        "type": "node",
                        "id": 1,
                        "lat": 52.5201,
                        "lon": 13.405,
                        "tags": {"amenity": "bench", "seats": "3"},
                    },
                ]
            },
            (52.52, 13.405),
        )

        self.assertEqual([bench.osm_id for bench in result], [1, 2])
        self.assertEqual(result[0].tags["seats"], "3")
        self.assertEqual(result[1].tags["backrest"], "yes")

    def test_distances_are_displayed_in_metres_and_kilometres(self):
        self.assertEqual(format_distance(120), "120 m")
        self.assertEqual(format_distance(1250), "1,2 km")
        self.assertAlmostEqual(distance_in_metres(0, 0, 0, 1), 111_195, delta=5)


if __name__ == "__main__":
    unittest.main()
