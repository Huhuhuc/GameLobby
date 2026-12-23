local moon=require "moon"
local socket=require "moon.socket"
moon.dispatch("lua",function(_,_,cmd,fd)
    if cmd~="open" then return end
    local upstream=socket.connect("127.0.0.1",8890,"tcp",3000)
    if upstream then
        socket.settimeout(fd,120)
        socket.settimeout(upstream,130)
        while true do
            local request=socket.read(fd,"\n",1024)
            if not request then break end
            socket.write(upstream,request.."\n")
            local response=socket.read(upstream,"\n",16384)
            if not response then break end
            socket.write(fd,response.."\n")
        end
        socket.close(upstream)
    end
    socket.close(fd)
    moon.quit()
end)
