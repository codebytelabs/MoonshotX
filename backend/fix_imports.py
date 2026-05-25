import glob

for f in glob.glob('__tests__/*.py'):
    with open(f, 'r') as file:
        content = file.read()
    
    content = content.replace('from backend.', 'from ')
    
    with open(f, 'w') as file:
        file.write(content)
