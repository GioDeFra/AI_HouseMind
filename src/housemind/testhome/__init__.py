"""The test home: a recorded home replayed in a development Home Assistant (M3).

Home Assistant runs next to the services (deploy/test-home.yaml). The replay prepares it on the first start,
imports the past of the dataset as long-term statistics and then writes the readings hour by hour, as the
sensors of a real home would. HouseMind reads it through the connector, exactly as it reads a real home.
"""
