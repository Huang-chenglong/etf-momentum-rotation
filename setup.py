from setuptools import setup


setup(
    name="tdx-etf-momentum-rotation",
    version="0.1.0",
    description="A cost-aware ETF momentum rotation backtester for TongdaXin daily data",
    long_description=open("README.md", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    py_modules=["etf_rotation"],
    package_dir={"": "src"},
    python_requires=">=3.10",
    install_requires=["numpy>=1.24,<3", "pandas>=2.0,<4"],
    entry_points={"console_scripts": ["etf-rotation=etf_rotation:main"]},
)
