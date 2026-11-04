"""The Desktop transport never changes identity or replays an uncertain action."""
import threading
import time
from uuid import uuid4
import pytest
from server.browser_relay import Relay


def setup():
    relay=Relay();owner,device,instance=map(str,[uuid4(),uuid4(),uuid4()])
    # First poll registers the connector; avoid waiting for its empty mailbox.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(relay.condition,'wait',lambda timeout:None)
        ticks=iter([0,0,0,16])
        patch.setattr('server.browser_relay.time.monotonic',lambda:next(ticks))
        assert relay.poll(owner,device,instance,'grant','Desktop') is None
    relay.peers[owner,device]['seen']=time.monotonic()
    target=next(iter(relay.providers(owner).values()))
    return relay,owner,device,instance,target


def test_delivery_owned_once_and_reply_bound_to_instance():
    relay,owner,device,instance,target=setup();results=[]
    thread=threading.Thread(target=lambda:results.append(relay.request(owner,target,str(uuid4()),'tools/call',{'name':'browser_click'})))
    thread.start();command=relay.poll(owner,device,instance,'grant','Desktop')
    with pytest.raises(ValueError):relay.reply(owner,device,str(uuid4()),command['id'],{'value':{}})
    with pytest.raises(ValueError):relay.reply(str(uuid4()),device,instance,command['id'],{'value':{}})
    relay.reply(owner,device,instance,command['id'],{'value':{'content':[]}})
    thread.join(2);assert results==[{'content':[]}]
    with pytest.raises(ValueError):relay.reply(owner,device,instance,command['id'],{'value':{}})
    assert not relay.calls and not relay.peers[owner,device]['queue']


def test_revocation_unblocks_waiter_and_drops_provider():
    relay,owner,device,instance,target=setup();errors=[]
    def call():
        try:relay.request(owner,target,str(uuid4()),'start',{})
        except ValueError as e:errors.append(str(e))
    thread=threading.Thread(target=call);thread.start()
    relay.poll(owner,device,instance,'grant','Desktop')
    relay.grants(owner,{})
    thread.join(2)
    assert errors and not relay.providers(owner) and not relay.calls


def test_other_owner_grants_cannot_revoke_or_discover():
    relay,owner,device,instance,target=setup()
    relay.grants(str(uuid4()),{})
    assert relay.providers(owner)
    assert not relay.providers(str(uuid4()))
    relay.grants(owner,{device:'changed'})
    with pytest.raises(ValueError):relay.peer(owner,target)


def test_stale_connector_is_not_discoverable():
    relay,owner,device,instance,target=setup()
    relay.peers[owner,device]['seen']-=91
    assert not relay.providers(owner)
    with pytest.raises(ValueError):relay.peer(owner,target)
