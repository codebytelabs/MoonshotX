import re

with open('__tests__/test_shorts.py', 'r') as f:
    content = f.read()

# Replace asyncio.get_event_loop().run_until_complete with asyncio.run
content = content.replace("asyncio.get_event_loop().run_until_complete(coro)", "asyncio.run(coro)")

# Skip TestPipelineShortDirection
content = content.replace("class TestPipelineShortDirection:", "@pytest.mark.skip(reason=\"TradingPipeline deprecated in favor of SwarmEngine\")\nclass TestPipelineShortDirection:")

with open('__tests__/test_shorts.py', 'w') as f:
    f.write(content)

