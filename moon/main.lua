-- Per-connection actors follow the Moon guess_game example. The coordinator
-- owns the match state. There is exactly one outstanding request per player.
if _G["__init__"] then
    return {thread=4, enable_stdout=true, loglevel="WARN"}
end
local moon=require "moon"
local socket=require "moon.socket"
moon.async(function()
    local listener=assert(socket.listen("127.0.0.1",8889,moon.PTYPE_SOCKET_TCP))
    while true do
        local actor=moon.new_service({name="player",file="player.lua"})
        local fd=socket.accept(listener,actor)
        if fd then moon.send("lua",actor,"open",fd) else moon.kill(actor) end
    end
end)
moon.shutdown(function() moon.quit() end)
