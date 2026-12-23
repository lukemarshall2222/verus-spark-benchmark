package Spark_Escape_Hatches
  with SPARK_Mode
is
   procedure Imported (X : Integer)
   with Import, Pre => X > 0;
end Spark_Escape_Hatches;

