set -eu
g++ -std=c++17 -O2 -Wall -Wextra -Werror -fPIC -shared src/matcher.cpp -o /tmp/matcher.so
cmake -S /net -B /tmp/net -DBUILD_TESTING=OFF -DCMAKE_BUILD_TYPE=Release >/tmp/config.log
cmake --build /tmp/net --target scene_server replay -j 4 >/tmp/build.log
python3 tests/algorithm.py
exec python3 -u src/lobby.py
