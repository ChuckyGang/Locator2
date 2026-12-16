#!/bin/bash
# Start both Locator2 sites in the container. If one of them stops, the other is
# stopped too and the container ends, so Docker can restart it as a whole.
uvicorn locator2.public:app --host 0.0.0.0 --port 8080 &
uvicorn locator2.admin:app --host 0.0.0.0 --port 8081 &
trap 'kill $(jobs -p) 2>/dev/null' TERM INT
wait -n
status=$?
kill $(jobs -p) 2>/dev/null
wait
exit $status
