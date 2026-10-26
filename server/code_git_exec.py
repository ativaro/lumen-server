"""Bound the trusted Git child's heap without a text/file-size restriction."""
import os
import resource
import sys

if __name__=='__main__':
    memory=int(sys.argv[1])
    resource.setrlimit(resource.RLIMIT_DATA,(memory,memory))
    os.execv(sys.argv[2],sys.argv[2:])
